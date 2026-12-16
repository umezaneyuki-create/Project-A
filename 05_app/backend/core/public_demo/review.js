(() => {
  const el = id => document.getElementById("fixed-" + id);
  const dialog = el("form"), op = el("op"), input = el("text");
  el("day").onchange = event => {
    if (event.target.value && event.target.checkValidity())
      location.assign(location.pathname + "?demo_day=" + event.target.value);
  };
  const tools = op.dataset.tools.split(",").filter(Boolean);
  for (const label of tools) op.add(new Option(label, label));
  const fill = () => {
    input.value = op.value === "水分を登録" ? "麦茶 1杯（150mL）" :
      op.value === "連絡を送信" ? "" : op.value.startsWith("活動予定") ?
        "交流室での体操（体験用・実績なし）" : input.dataset.sample || "体験用のサンプルです。";
  };
  op.onchange = fill;
  el("open").disabled = !tools.length;
  el("open").onclick = () => { fill(); dialog.showModal(); };
  el("close").onclick = () => dialog.close();
  const done = () => {
    dialog.close();
    input.value = "";
    el("status").textContent = "体験操作が完了しました。入力内容は保存されません。";
    el("status").scrollIntoView({block:"nearest"});
  };
  el("done").onclick = done;
  document.addEventListener("submit", event => {
    const form = event.target;
    if (form.closest("#fixed-demo") || form.method === "get") return;
    event.preventDefault();
    event.stopImmediatePropagation();
    if (event.submitter && !event.submitter.disabled &&
        /\/water-records\/\d+\/add\/$/.test(form.action) && tools.includes("水分を登録")) {
      done();
    } else if (location.pathname === "/staff/activity-plans/" && event.submitter &&
        !event.submitter.disabled && tools.includes(({create:"活動予定を登録",edit:"活動予定を編集",
          delete:"活動予定を削除"})[form.elements.intent?.value])) {
      if (confirm("体験操作を完了しますか？ 入力内容は保存されません。")) done();
    } else if (location.pathname === "/family/messages/new/" && tools.includes("連絡を送信") &&
        event.submitter?.value === "review") {
      if (confirm("送信を体験しますか？ 実際には送信されません。")) done();
    } else {
      el("status").textContent = "この操作は保存できません。上部の「操作体験」をご利用ください。";
      el("status").scrollIntoView({block:"nearest"});
    }
  }, true);
  window.addEventListener("pageshow", e => { if (e.persisted) location.reload(); });
  document.querySelectorAll("form").forEach(f => f.autocomplete = "off");
})();
