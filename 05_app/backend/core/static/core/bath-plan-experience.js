(() => {
  'use strict';
  const form = document.getElementById('bath-plan-form');
  if (!form) return;
  const rows = [...form.querySelectorAll('tr[data-slot-id]')];
  const candidates = new Map([...document.querySelectorAll('#candidate-data [data-user-id]')].map(node => [node.dataset.userId, {name: node.dataset.name, kind: node.dataset.kind}]));
  const initial = rows.map(row => ({slot: row.dataset.slotId, user: row.querySelector('.plan-user').value, staff: row.querySelector('.plan-staff').value}));
  const list = document.getElementById('unassigned-list');
  const status = document.getElementById('bath-operation-status');
  const cards = document.getElementById('mobile-slot-cards');
  const mobileDialog = document.getElementById('bath-mobile-dialog');
  const modalBody = document.getElementById('bath-mobile-body');
  const modalTitle = document.getElementById('bath-mobile-title');
  const modalApply = document.getElementById('bath-mobile-apply');
  const footer = form.querySelector('.bath-footer');
  if (window.ResizeObserver) new ResizeObserver(() => {
    form.closest('.bath-shell').style.setProperty('--bath-footer-space', `${footer.offsetHeight + 28}px`);
  }).observe(footer);
  let operations = [], selected = null, submitting = false;
  const userFor = row => row.querySelector('.plan-user').value;
  const canEdit = row => row.dataset.editable === '1' && row.dataset.locked !== '1';
  const slotNumber = row => Number(row.dataset.slotId);
  const userName = (id, row) => candidates.get(id)?.name || row?.querySelector('.plan-user')?.selectedOptions[0]?.textContent || '利用者';
  const dirty = () => operations.length > 0 || rows.some((row, i) => userFor(row) !== initial[i].user || row.querySelector('.plan-staff').value !== initial[i].staff);
  function optionFor(select, id) { return [...select.options].find(option => option.value === id); }
  function choose(user, from) { selected = {user, from}; status.textContent = `${userName(user, from)}を選択しました。空き枠を選んでください。`; render(); }
  function apply(user, from, to) {
    if (userFor(to)) {
      status.textContent = 'この入浴枠には別の利用者が割り当てられています。移動する場合は、先に現在の利用者の割当を解除してください。';
      return;
    }
    if (!candidates.has(user) || !canEdit(to) || userFor(to) || (from && (!canEdit(from) || userFor(from) !== user)) || from === to) {
      status.textContent = 'この枠には割り当てできません。空き枠と利用者の状態を確認してください。';
      return;
    }
    const select = to.querySelector('.plan-user');
    if (!optionFor(select, user)) { status.textContent = '利用者候補を確認してください。'; return; }
    if (from) from.querySelector('.plan-user').value = '';
    select.value = user;
    operations.push(from ? {type:'move', user_id:Number(user), from:slotNumber(from), to:slotNumber(to)} : {type:'assign', user_id:Number(user), to:slotNumber(to)});
    selected = null; status.textContent = `${userName(user, to)}を仮割当しました。`; render();
  }
  function release(row) {
    const user = userFor(row);
    if (!user || !canEdit(row)) return;
    row.querySelector('.plan-user').value = '';
    operations.push({type:'release', user_id:Number(user), from:slotNumber(row)});
    selected = null; status.textContent = '利用者の割当を仮解除しました。'; render();
  }
  function personButton(user, from) {
    const button = document.createElement('button'); button.type = 'button'; button.className = 'bath-person';
    button.textContent = userName(user, from) + (candidates.get(user)?.kind ? `（${candidates.get(user).kind}）` : '');
    if (candidates.has(user) && (!from || canEdit(from))) {
      button.draggable = true;
      button.addEventListener('dragstart', event => { selected = {user, from}; event.dataTransfer.setData('text/plain', user); event.dataTransfer.effectAllowed = 'move'; rows.forEach(row => row.classList.toggle('bath-drop-target', canEdit(row) && !userFor(row) && row !== from)); });
      button.addEventListener('dragend', () => { selected = null; render(); });
      button.addEventListener('click', () => choose(user, from));
    } else button.disabled = true;
    if (selected?.user === user) button.classList.add('is-selected');
    return button;
  }
  function render() {
    const assigned = new Set(rows.map(userFor).filter(Boolean));
    const unassigned = [...candidates.keys()].filter(id => !assigned.has(id));
    list.replaceChildren();
    if (!unassigned.length) { const empty = document.createElement('p'); empty.textContent = '全員割当済みです'; list.append(empty); }
    unassigned.forEach(id => list.append(personButton(id, null)));
    document.getElementById('unassigned-count').textContent = `${unassigned.length}名`;
    document.getElementById('mobile-unassigned-count').textContent = `${unassigned.length}名`;
    document.getElementById('count-unassigned').textContent = `${unassigned.length}名`;
    document.getElementById('count-assigned').textContent = `${assigned.size}名`;
    document.getElementById('count-empty').textContent = `${rows.filter(row => !userFor(row)).length}枠`;
    const deletions = [];
    rows.forEach((row, i) => {
      const user = userFor(row), slot = row.querySelector('.bath-slot-user');
      slot.replaceChildren(); row.classList.toggle('bath-drop-target', !!selected && canEdit(row) && !user && row !== selected.from);
      row.classList.toggle('bath-changed', user !== initial[i].user || row.querySelector('.plan-staff').value !== initial[i].staff);
      if (user) {
        slot.append(personButton(user, row));
        if (canEdit(row)) { const clear = document.createElement('button'); clear.type='button'; clear.className='bath-clear'; clear.textContent='割当解除'; clear.addEventListener('click', () => release(row)); slot.append(clear); }
      } else {
        const empty = document.createElement('button'); empty.type='button'; empty.className='bath-empty'; empty.textContent='空き枠'; empty.disabled=!selected || !canEdit(row); empty.addEventListener('click', () => { if (selected) apply(selected.user, selected.from, row); }); slot.append(empty);
      }
      if ((initial[i].user || initial[i].staff) && !user && !row.querySelector('.plan-staff').value) deletions.push(row.querySelector('td:nth-child(2)').textContent.trim());
    });
    renderMobileCards();
    document.getElementById('dirty-status').textContent = dirty() ? '未保存の変更があります' : '未保存の変更はありません';
    document.getElementById('deletion-summary').textContent = deletions.length ? `削除予定：${deletions.join('、')}` : '削除予定の枠はありません';
  }
  function mobileButton(text, action, className='activity-button activity-button--secondary') {
    const button = document.createElement('button'); button.type = 'button'; button.className = className;
    button.textContent = text; button.addEventListener('click', action); return button;
  }
  function openMobile(title, applyAction) {
    modalTitle.textContent=title; modalBody.replaceChildren(); modalApply.hidden=!applyAction;
    modalApply.onclick=applyAction || null;
    if (typeof mobileDialog.showModal === 'function') mobileDialog.showModal();
    else mobileDialog.setAttribute('open','open');
  }
  function closeMobile() { if (typeof mobileDialog.close === 'function') mobileDialog.close(); else mobileDialog.removeAttribute('open'); }
  function mobileLabel(text, control) {
    const label=document.createElement('label'); label.className='bath-modal-field';
    const span=document.createElement('span'); span.textContent=text; label.append(span,control); return label;
  }
  function slotLabel(row) { return row.querySelector('td:nth-child(2)').textContent.trim().replace(/\s+/g,' '); }
  function openUnassigned(targetRow=null) {
    const assigned = new Set(rows.map(userFor).filter(Boolean));
    const available = [...candidates.keys()].filter(id => !assigned.has(id));
    let chosen='';
    openMobile(targetRow ? `${slotLabel(targetRow)}｜利用者を割り当てる` : '未割当利用者', () => {
      if (!chosen) return;
      if (targetRow) apply(chosen,null,targetRow); else choose(chosen,null);
      closeMobile();
    });
    modalApply.disabled=true;
    const note=document.createElement('p'); note.textContent=`未割当 ${available.length}名`; modalBody.append(note);
    if (!available.length) { const empty=document.createElement('p'); empty.textContent='全員割当済みです'; modalBody.append(empty); }
    available.forEach(id => { const radio=document.createElement('input'); radio.type='radio'; radio.name='bath-mobile-user'; radio.value=id; radio.addEventListener('change',()=>{chosen=id;modalApply.disabled=false;}); modalBody.append(mobileLabel(`${candidates.get(id).name}（${candidates.get(id).kind}）`,radio)); });
  }
  function openChange(row) {
    const staff=row.querySelector('.plan-staff'); const staffSelect=staff.cloneNode(true); staffSelect.value=staff.value; staffSelect.removeAttribute('id'); staffSelect.disabled=staff.disabled;
    const destination=document.createElement('select'); destination.append(new Option('移動しない',''));
    rows.filter(other=>other!==row && canEdit(other) && !userFor(other)).forEach(other=>destination.append(new Option(slotLabel(other),other.dataset.slotId)));
    openMobile(`${slotLabel(row)}｜割当内容を変更`,()=>{
      const target=rows.find(other=>other.dataset.slotId===destination.value);
      if (target && userFor(row)) apply(userFor(row),row,target);
      if (!staff.disabled) staff.value=staffSelect.value;
      closeMobile(); render();
    });
    modalApply.disabled=false;
    const current=document.createElement('p'); current.textContent=`利用者：${userFor(row) ? userName(userFor(row),row) : '未割当'}`; modalBody.append(current);
    if (userFor(row) && candidates.has(userFor(row))) modalBody.append(mobileLabel('入浴枠を移動する',destination));
    modalBody.append(mobileLabel('担当職員',staffSelect));
    if (userFor(row)) modalBody.append(mobileButton('割当解除',()=>{release(row); closeMobile();},'bath-clear'));
  }
  function openBulk() {
    const bulk=document.getElementById('bulk-staff').cloneNode(true); bulk.value=document.getElementById('bulk-staff').value; bulk.removeAttribute('id');
    const chosen=new Map();
    openMobile('担当職員一括設定',()=>{
      const checked=[...chosen.entries()].filter(([,box])=>box.checked);
      if (!checked.length) return;
      document.getElementById('bulk-staff').value=bulk.value;
      rows.forEach(row=>{const box=row.querySelector('.bulk-target'); if (!box.disabled) box.checked=!!chosen.get(row)?.checked;});
      document.getElementById('apply-staff').click(); closeMobile();
    });
    modalApply.disabled=true;
    modalBody.append(mobileLabel('担当職員',bulk));
    const all=document.createElement('input'); all.type='checkbox'; const count=document.createElement('p');
    const refresh=()=>{const n=[...chosen.values()].filter(box=>box.checked).length;count.textContent=`選択 ${n}枠`;modalApply.disabled=n===0;all.checked=chosen.size>0 && n===chosen.size;};
    all.addEventListener('change',()=>{chosen.forEach(box=>{box.checked=all.checked;});refresh();}); modalBody.append(mobileLabel('全件選択',all),count);
    rows.filter(row=>canEdit(row) && !row.querySelector('.bulk-target').disabled).forEach(row=>{const box=document.createElement('input');box.type='checkbox';box.addEventListener('change',refresh);chosen.set(row,box);const info=`${slotLabel(row)}｜${userFor(row) ? userName(userFor(row),row) : '利用者未割当'}｜${row.querySelector('.plan-staff').selectedOptions[0].textContent}`;modalBody.append(mobileLabel(info,box));}); refresh();
  }
  function renderMobileCards() {
    cards.replaceChildren(); let group='';
    rows.forEach(row=>{
      const groupRow=row.previousElementSibling;
      if (groupRow?.classList.contains('bath-group')) group=groupRow.textContent.trim();
      if (group && (cards.lastElementChild?.dataset.group !== group)) { const heading=document.createElement('h3');heading.textContent=group;heading.dataset.group=group;cards.append(heading); }
      const card=document.createElement('article');card.className='bath-mobile-card';card.dataset.group=group;
      const heading=document.createElement('h4');heading.textContent=slotLabel(row);card.append(heading);
      const person=document.createElement('p');person.textContent=`利用者：${userFor(row) ? userName(userFor(row),row) : '未割当'}`;card.append(person);
      const staff=document.createElement('p');staff.textContent=`担当職員：${row.querySelector('.plan-staff').selectedOptions[0].textContent}`;card.append(staff);
      if (row.dataset.locked==='1') { const lock=document.createElement('p');lock.textContent='🔒 変更不可';card.append(lock); }
      else if (canEdit(row)) {
        if (!userFor(row)) card.append(mobileButton('利用者を割り当てる',()=>{if(selected) apply(selected.user,selected.from,row); else openUnassigned(row);}));
        card.append(mobileButton(userFor(row) ? '割当内容を変更' : '担当職員を設定・変更',()=>openChange(row)));
      }
      cards.append(card);
    });
  }
  document.getElementById('mobile-unassigned-open').addEventListener('click',()=>openUnassigned());
  document.getElementById('mobile-bulk-open').addEventListener('click',openBulk);
  mobileDialog.querySelectorAll('[data-bath-modal-close]').forEach(button=>button.addEventListener('click',closeMobile));
  mobileDialog.addEventListener('click',event=>{if(event.target===mobileDialog)closeMobile();});
  rows.forEach(row => {
    row.addEventListener('dragover', event => { if (selected && canEdit(row) && row !== selected.from) { event.preventDefault(); event.dataTransfer.dropEffect=userFor(row) ? 'none' : 'move'; } });
    row.addEventListener('drop', event => { event.preventDefault(); if (selected && event.dataTransfer.getData('text/plain') === selected.user) apply(selected.user, selected.from, row); });
    row.querySelector('.plan-staff').addEventListener('change', render);
  });
  document.getElementById('clear-selection').addEventListener('click', () => { selected=null; status.textContent='選択を解除しました。'; render(); });
  document.getElementById('bulk-all').addEventListener('change', event => rows.forEach(row => { const box=row.querySelector('.bulk-target'); if (!box.disabled) box.checked=event.target.checked; }));
  document.getElementById('apply-staff').addEventListener('click', () => { const value=document.getElementById('bulk-staff').value; rows.forEach(row => { const staff=row.querySelector('.plan-staff'); if (canEdit(row) && row.querySelector('.bulk-target').checked && !staff.disabled && optionFor(staff,value)) staff.value=value; }); status.textContent='担当職員を仮反映しました。'; render(); });
  form.addEventListener('reset', () => { setTimeout(() => { operations=[]; selected=null; submitting=false; status.textContent='未保存の変更を破棄しました。'; render(); }, 0); });
  form.addEventListener('submit', event => {
    const changedDeletions = rows.filter((row,i) => (initial[i].user || initial[i].staff) && !userFor(row) && !row.querySelector('.plan-staff').value);
    if (changedDeletions.length && !form.elements.confirm_deletions.checked) { event.preventDefault(); status.textContent='削除対象を確認し、チェックしてください。'; return; }
    document.getElementById('planned-rows').value=JSON.stringify(rows.map(row => ({slot_id:slotNumber(row), facility_user_id:userFor(row)||null, assigned_staff_id:row.querySelector('.plan-staff').value||null})));
    document.getElementById('operation-sequence').value=JSON.stringify(operations); submitting=true;
  });
  window.addEventListener('beforeunload', event => { if (dirty() && !submitting) { event.preventDefault(); event.returnValue=''; } });
  form.classList.add('bath-js'); render();
})();
