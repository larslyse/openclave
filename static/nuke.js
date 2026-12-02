// NUKE on the desktop home page (nuke.py). Lift the clear cover, press the
// red button, then the dialog: scope, what to keep, type NUKE, go. The job
// runs on the server; this polls /api/nuke/status and reloads when done.
(() => {
  const wrap = document.getElementById('nuke-wrap');
  if (!wrap) return;
  const lid = document.getElementById('nuke-lid');
  const btn = document.getElementById('nuke-btn');
  const esc = s => String(s ?? '').replace(/[&<>"']/g, c => ({'&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;'}[c]));
  let closeTimer = null;

  function setOpen(open) {
    wrap.classList.toggle('open', open);
    btn.disabled = !open;
    btn.tabIndex = open ? 0 : -1;
    clearTimeout(closeTimer);
    if (open) closeTimer = setTimeout(() => setOpen(false), 6000);  // the cover drops back
  }
  lid.onclick = () => { setOpen(true); btn.focus(); };
  btn.onclick = () => { setOpen(false); openDialog(); };

  async function api(path, options = {}) {
    const res = await fetch(path, {headers: {'Content-Type': 'application/json'}, ...options});
    let body = null;
    try { body = await res.json(); } catch (e) {}
    if (!res.ok) throw new Error(body?.detail || `Request failed (${res.status})`);
    return body;
  }

  const dlg = document.createElement('dialog');
  dlg.className = 'nuke-dialog';
  document.body.appendChild(dlg);
  dlg.addEventListener('cancel', e => { if (dlg.dataset.running) e.preventDefault(); });

  async function openDialog(scope = 'all') {
    let p;
    try { p = await api(`/api/nuke?scope=${encodeURIComponent(scope)}`); }
    catch (e) { alert(e.message); return; }
    if (p.status?.state === 'running') { showProgress(); if (!dlg.open) dlg.showModal(); return; }
    const plural = (n, w) => `${n} ${w}${n === 1 ? '' : 's'}`;
    const managerName = p.agents.find(a => a.manager)?.name;
    dlg.innerHTML = `
      <h2>☢ Nuke</h2>
      <p>This wipes chats so you can start fresh. A full backup (.tgz) is saved first, so it can be undone by hand.</p>
      ${p.claves.length ? `<div class="nk-sec"><label style="align-items:center">What to nuke
        <select class="nk-scope"><option value="all">Everything</option>${p.claves.map(c => `<option value="${esc(c.id)}"${c.id === p.scope ? ' selected' : ''}>Clave: ${esc(c.name)}</option>`).join('')}</select></label></div>` : ''}
      <div class="nk-sec"><div class="nk-count">Removes <b>${plural(p.chats, 'chat')}</b> from ${plural(p.agents.length, 'agent')} (${p.agents.map(a => esc(a.name)).join(', ') || 'none'})${p.rooms ? ` and ${plural(p.rooms, 'group chat')}` : ''}.</div></div>
      <div class="nk-sec">
        <label><input type="checkbox" class="nk-keep" checked> <span>Keep a compressed history of all chats
          <small>One file, chat-history.md: a few bullets per agent with the decisions, facts and open items. ${p.llm ? 'Written by a fast model (Haiku), takes a minute or two.' : 'No Anthropic key: only recap lines and chat titles.'}</small></span></label>
        <label><input type="checkbox" class="nk-agents"> <span>Also purge the agents
          <small>purged-agents.md keeps every persona and mission in full, plus model, tools and clave.${p.manager ? ` The manager${managerName ? ` (${esc(managerName)})` : ''} stays unless you tick the next box.` : ' The manager is in every clave and stays.'}</small></span></label>
        ${p.manager ? `<label class="nk-mgr-row off"><input type="checkbox" class="nk-mgr" disabled> <span>Also purge the manager
          <small>You'll set up a new one afterwards (Control Panel → Ready-made agents).</small></span></label>` : ''}
      </div>
      ${p.busy.length ? `<p class="nk-warn">${esc(p.busy.join(', '))} is replying right now; wait until it's done.</p>` : ''}
      <p class="nk-warn nk-err" hidden></p>
      <div class="nk-actions">
        <button type="button" class="nk-cancel">Cancel</button>
        <input type="text" class="nk-confirm" placeholder="type NUKE" autocomplete="off" spellcheck="false">
        <button type="button" class="nk-go" disabled>NUKE</button>
      </div>`;
    const $ = s => dlg.querySelector(s);
    $('.nk-scope')?.addEventListener('change', e => openDialog(e.target.value));
    $('.nk-cancel').onclick = () => dlg.close();
    const agentsBox = $('.nk-agents'), mgr = $('.nk-mgr');
    agentsBox.onchange = () => {
      if (!mgr) return;
      mgr.disabled = !agentsBox.checked;
      if (!agentsBox.checked) mgr.checked = false;
      $('.nk-mgr-row').classList.toggle('off', !agentsBox.checked);
    };
    const confirm = $('.nk-confirm'), go = $('.nk-go');
    confirm.oninput = () => { go.disabled = confirm.value.trim() !== 'NUKE' || p.busy.length > 0; };
    go.onclick = async () => {
      go.disabled = true;
      try {
        await api('/api/nuke', {method: 'POST', body: JSON.stringify({
          scope: $('.nk-scope')?.value || 'all', keep_history: $('.nk-keep').checked,
          purge_agents: agentsBox.checked, purge_manager: !!mgr?.checked, confirm: confirm.value,
        })});
        showProgress();
      } catch (e) {
        const err = $('.nk-err'); err.textContent = e.message; err.hidden = false;
        go.disabled = false;
      }
    };
    if (!dlg.open) dlg.showModal();
    confirm.focus();
  }

  function showProgress() {
    dlg.dataset.running = '1';
    dlg.innerHTML = `<h2>☢ Nuking…</h2><p class="nk-phase">Starting</p><div class="nk-bar"><div></div></div>`;
    const tick = async () => {
      let s;
      try { s = await api('/api/nuke/status'); } catch (e) { setTimeout(tick, 1500); return; }
      if (s.state === 'running') {
        dlg.querySelector('.nk-phase').textContent = s.total ? `${s.phase}: ${s.done} of ${s.total}` : s.phase;
        dlg.querySelector('.nk-bar > div').style.width = s.total ? `${Math.round(100 * s.done / s.total)}%` : '5%';
        setTimeout(tick, 1000);
        return;
      }
      delete dlg.dataset.running;
      if (s.state === 'error') {
        dlg.innerHTML = `<h2>☢ Nuke stopped</h2><p class="nk-warn">${esc(s.error)}</p>
          <div class="nk-actions"><button type="button" class="nk-close">Close</button></div>`;
        dlg.querySelector('.nk-close').onclick = () => dlg.close();
        return;
      }
      const files = (s.files || []).map(f => `<li><code>${esc(f)}</code></li>`).join('');
      dlg.innerHTML = `<h2>☢ Nuked</h2>
        ${files ? `<p>Kept in the vault, next to the Agents folder:</p><ul>${files}</ul>` : ''}
        <p>Backup: <code>${esc(s.backup)}</code></p>
        <p>${s.restarting ? 'OpenClave is restarting to drop the removed agents…' : (s.removed_agents?.length ? 'Restart OpenClave to drop the removed agents.' : '')}</p>
        <div class="nk-actions"><button type="button" class="nk-close">Reload</button></div>`;
      dlg.querySelector('.nk-close').onclick = () => location.reload();
      if (s.restarting) waitForRestart();
    };
    tick();
  }

  async function waitForRestart() {
    await new Promise(r => setTimeout(r, 5000));
    for (let i = 0; i < 60; i++) {
      try { if ((await fetch('/api/version')).ok) { location.reload(); return; } } catch (e) {}
      await new Promise(r => setTimeout(r, 1000));
    }
  }
})();
