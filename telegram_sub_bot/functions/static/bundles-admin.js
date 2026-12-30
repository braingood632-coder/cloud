// صفحة «الاشتراك المشترك» في لوحة الأدمن.
// تنرفع مع سيرفر البوت (Render) وتنضاف للوحة الأدمن من /config.js، فما تحتاج إعادة رفع الموقع على Firebase.
// الفكرة: تختار قروبين أو أكثر، واللي يشترك في أي قروب منها يكتب في الكل باشتراك واحد.
const SITE = location.origin;
const [{ $, esc, toast, authErrorMessage }, { CFG, auth, db, onAuthStateChanged, collection, onSnapshot }] = await Promise.all([
  import(SITE + "/assets/common.js"),
  import(SITE + "/assets/firebase.js"),
]);

const ID = "bundles";
const API = ((window.CLOUD_CONFIG || CFG || {}).apiBase || "").replace(/\/$/, "");
const state = { groups: [], owners: [], ready: 0, editing: null, picked: new Set(), busy: false };

// ---------------------------------------------------------------------------
// زر الصفحة في القائمة الجانبية وقائمة الجوال (لوحة الأدمن تعيد رسم القائمة، فنرجّع الزر كل مرة)
// ---------------------------------------------------------------------------
const isMine = () => location.hash.slice(1) === ID;

function fixNav(nav) {
  if (!nav || !nav.firstElementChild) return;
  let link = nav.querySelector(`a[href="#${ID}"]`);
  if (!link) {
    link = document.createElement("a");
    link.href = "#" + ID;
    link.innerHTML = "<span>🔗</span>الاشتراك المشترك";
    const after = nav.querySelector('a[href="#groups"]');
    if (after) after.after(link); else nav.appendChild(link);
  }
  for (const a of nav.querySelectorAll("a[href^='#']")) {
    const want = isMine() ? a === link : a.classList.contains("active") && a !== link;
    if (a.classList.contains("active") !== want) a.classList.toggle("active", want);
  }
}

function fixAll() {
  fixNav($("#nav"));
  fixNav($("#mnav"));
  const main = $("#main");
  if (!main) return;
  let mine = $("#bundlesMain");
  if (!mine) {
    mine = document.createElement("main");
    mine.className = "main";
    mine.id = "bundlesMain";
    mine.hidden = true;
    main.after(mine);
  }
  main.hidden = isMine();
  mine.hidden = !isMine();
}

for (const sel of ["#nav", "#mnav"]) {
  const el = $(sel);
  if (el) new MutationObserver(fixAll).observe(el, { childList: true });
}
window.addEventListener("hashchange", () => { fixAll(); if (isMine()) draw(); });

// ---------------------------------------------------------------------------
// البيانات
// ---------------------------------------------------------------------------
onAuthStateChanged(auth, (user) => {
  if (!user) return;
  const listen = (col, key) => onSnapshot(collection(db, col), (s) => {
    state[key] = s.docs.map((d) => ({ id: d.id, ...d.data() }));
    if (!state[key + "Ok"]) { state[key + "Ok"] = true; state.ready += 1; }
    fixAll();
    if (isMine() && !state.busy) draw();
  }, (err) => console.error(err));
  listen("groups", "groups");
  listen("owners", "owners");
});

const ownerName = (uid) => state.owners.find((o) => o.id === uid)?.name || "-";
const titleOf = (g) => g.title || g.id;

function bundles() {
  const map = new Map();
  for (const g of state.groups) {
    if (!g.bundleId) continue;
    if (!map.has(g.bundleId)) map.set(g.bundleId, []);
    map.get(g.bundleId).push(g);
  }
  return [...map.entries()].map(([id, groups]) => ({ id, groups }));
}

async function callApi(payload) {
  const token = await auth.currentUser.getIdToken();
  const res = await fetch(API + "/api/admin/bundles", {
    method: "POST",
    headers: { Authorization: "Bearer " + token, "Content-Type": "application/json" },
    body: JSON.stringify(payload),
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(body.error || "error");
  return body;
}

const ERRORS = {
  need_two: "اختر قروبين على الأقل.",
  not_linked: "واحد من القروبات ما عاد مربوط بالبوت.",
  not_allowed: "الحد الأقصى 20 قروب في الاشتراك المشترك الواحد.",
};

// ---------------------------------------------------------------------------
// الصفحة
// ---------------------------------------------------------------------------
function draw() {
  const box = $("#bundlesMain");
  if (!box) return;
  if (state.ready < 2) { box.innerHTML = '<div class="loader">جاري التحميل…</div>'; return; }
  const list = bundles();
  const groups = state.groups.filter((g) => g.active !== false)
    .sort((a, b) => String(titleOf(a)).localeCompare(String(titleOf(b)), "ar"));
  const editing = state.editing;
  const otherBundleTitle = (g) => {
    if (!g.bundleId || g.bundleId === editing) return "";
    const mates = state.groups.filter((x) => x.bundleId === g.bundleId && x.id !== g.id).map(titleOf);
    return mates.length ? ` <span class="sub">(مربوط حالياً مع ${esc(mates.join("، "))})</span>` : "";
  };

  box.innerHTML = `
    <div class="page-head"><div><h1>الاشتراك المشترك</h1>
      <p>اربط قروبين أو أكثر باشتراك واحد: اللي يشترك في أي قروب منها يكتب في الكل بدون اشتراك ثاني. ربط القروبات بالبوت نفسه يبقى مثل ما هو من صفحة «ربط قروب».</p></div></div>

    <div class="panel" id="bundleEditor">
      <div class="panel-head"><h2>${editing ? "✏️ تعديل الاشتراك المشترك" : "➕ اشتراك مشترك جديد"}</h2></div>
      <p class="muted">اختر القروبات (قروب، قروبين، ثلاثة أو أكثر):</p>
      <div class="chips" id="bundlePick">
        ${groups.map((g) => `<label class="chip"><input type="checkbox" value="${esc(g.id)}" ${state.picked.has(g.id) ? "checked" : ""}/>
          <span>${esc(titleOf(g))} <span class="sub">${esc(ownerName(g.ownerUid))}</span>${otherBundleTitle(g)}</span></label>`).join("")
          || '<p class="empty">ما فيه قروبات مربوطة بالبوت.</p>'}
      </div>
      <div style="display:flex;gap:10px;margin-top:14px;flex-wrap:wrap">
        <button class="btn btn-primary" id="bundleSave">💾 حفظ</button>
        ${editing ? '<button class="btn btn-outline" id="bundleCancel">إلغاء التعديل</button>' : ""}
      </div>
      <p class="muted" style="margin-top:12px">ومن البوت: اكتب <b class="ltr">/share</b> داخل القروب الأول، وبعدها الكود اللي يعطيك إياه داخل القروب الثاني. و<b class="ltr">/unshare</b> يفصل القروب.</p>
    </div>

    <div class="panel"><div class="panel-head"><h2>الاشتراكات المشتركة الحالية</h2></div>
      ${list.length ? list.map((b) => `
        <div class="card" style="margin-bottom:12px;padding:14px">
          <b>🔗 ${b.groups.length} قروبات باشتراك واحد</b>
          <ul style="margin:8px 0">${b.groups.map((g) => `<li>${esc(titleOf(g))} <span class="sub">${esc(ownerName(g.ownerUid))}${g.active === false ? " · البوت خارج القروب" : ""}</span></li>`).join("")}</ul>
          <div style="display:flex;gap:8px;flex-wrap:wrap">
            <button class="btn btn-outline btn-sm" data-edit="${esc(b.id)}">تعديل</button>
            <button class="btn btn-danger btn-sm" data-del="${esc(b.id)}">فك الاشتراك المشترك</button>
          </div>
        </div>`).join("") : '<p class="empty">ما فيه اشتراك مشترك للحين.</p>'}
    </div>`;

  box.querySelectorAll("#bundlePick input").forEach((i) => i.addEventListener("change", () => {
    if (i.checked) state.picked.add(i.value); else state.picked.delete(i.value);
  }));
  $("#bundleCancel")?.addEventListener("click", () => { state.editing = null; state.picked = new Set(); draw(); });
  box.querySelectorAll("[data-edit]").forEach((b) => b.addEventListener("click", () => {
    state.editing = b.dataset.edit;
    state.picked = new Set(state.groups.filter((g) => g.bundleId === b.dataset.edit).map((g) => g.id));
    draw();
    $("#bundleEditor")?.scrollIntoView?.({ behavior: "smooth" });
  }));
  box.querySelectorAll("[data-del]").forEach((b) => b.addEventListener("click", async () => {
    if (!confirm("تفك الاشتراك المشترك؟ كل قروب بيحتاج اشتراك خاص فيه من جديد.")) return;
    await run({ action: "delete", bundleId: b.dataset.del }, "تم فك الاشتراك المشترك ✅");
  }));
  $("#bundleSave")?.addEventListener("click", async () => {
    const ids = [...state.picked];
    if (ids.length < 2 && !editing) return toast(ERRORS.need_two);
    if (ids.length < 2 && editing && !confirm("أقل من قروبين = يُلغى الاشتراك المشترك. متأكد؟")) return;
    const owners = new Set(state.groups.filter((g) => ids.includes(g.id)).map((g) => g.ownerUid));
    if (owners.size > 1 && !confirm("القروبات تابعة لأكثر من صاحب حساب. المشترك في قروب واحد بيكتب في قروبات الباقين بدون ما يدفع لهم. تكمل؟")) return;
    await run({ action: "save", bundleId: editing || "", groupIds: ids }, "تم حفظ الاشتراك المشترك ✅");
  });
}

async function run(payload, okText) {
  state.busy = true;
  try {
    await callApi(payload);
    state.editing = null;
    state.picked = new Set();
    toast(okText);
  } catch (err) {
    console.error(err);
    toast(ERRORS[err.message] || authErrorMessage(err) || "تعذر الحفظ، حاول مرة ثانية");
  } finally {
    state.busy = false;
    draw();
  }
}

fixAll();
if (isMine()) draw();
