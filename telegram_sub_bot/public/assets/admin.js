// لوحة أدمن المنصة: كل أصحاب القروبات، المستحقات، وتسجيل التحويلات
import {
  $, $$, esc, num, sar, fmtDate, fmtDateTime, toDate, isActive, statusBadge, PAID, toast, subEndText, adsLabel,
  summarize, renderDailyChart, renderPlanBars, ICONS, authErrorMessage, downloadCSV, normDigits,
} from "/assets/common.js";
import {
  CFG, auth, db, configured, onAuthStateChanged, signOut, doc, getDoc, setDoc, updateDoc, addDoc, deleteDoc,
  collection, query, where, onSnapshot, serverTimestamp, reload, sendEmailVerification,
} from "/assets/firebase.js";

const PAGES = [
  ["overview", "نظرة عامة", "📊"],
  ["accounts", "الحسابات", "🔐"],
  ["link", "ربط قروب", "🔗"],
  ["plans", "الباقات", "📦"],
  ["notices", "التنبيهات", "📢"],
  ["codes", "أكواد الاشتراك", "🎟️"],
  ["owners", "أصحاب القروبات", "👑"],
  ["groups", "كل القروبات", "👥"],
  ["subs", "كل الاشتراكات", "🧾"],
  ["payouts", "التحويلات", "💸"],
];
const state = { user: null, owners: [], groups: [], subs: [], payouts: [], notices: [], noticesOk: false, loaded: 0, q: "" };

$$(".logo").forEach((el) => (el.innerHTML = ICONS.cloud));
$$(".logout").forEach((b) => b.addEventListener("click", () => signOut(auth).then(() => location.replace("/"))));
document.addEventListener("click", (e) => {
  if (!e.target.closest("[data-logout]")) return;
  e.preventDefault();
  signOut(auth).then(() => location.replace("/"));
});
const page = () => (PAGES.some((p) => p[0] === location.hash.slice(1)) ? location.hash.slice(1) : "overview");

function renderNav() {
  const html = PAGES.map(([id, l, i]) => `<a href="#${id}" class="${page() === id ? "active" : ""}"><span>${i}</span>${l}</a>`).join("");
  $("#nav").innerHTML = html;
  // على الجوال القائمة الجانبية مخفية، فنضيف زر الخروج في القائمة العلوية
  $("#mnav").innerHTML = html + '<a href="#" data-logout><span>🚪</span>تسجيل الخروج</a>';
}
window.addEventListener("hashchange", () => { renderNav(); render(); });

const onErr = (err) => { console.error(err); toast(authErrorMessage(err)); };

if (configured) {
  onAuthStateChanged(auth, async (user) => {
    if (!user) return location.replace("/auth.html#login");
    state.user = user;
    $("#meEmail").textContent = user.email;
    let me = await getDoc(doc(db, "owners", user.uid));
    if (me.data()?.role !== "admin") {
      // محاولة تفعيل الأدمن فوراً (للإيميلات الموجودة في ADMIN_EMAILS بعد تأكيدها)
      await reload(user).catch(() => {});
      let claim = {};
      try {
        const res = await fetch(((window.CLOUD_CONFIG || {}).apiBase || "") + "/api/claim-admin", {
          method: "POST", headers: { Authorization: "Bearer " + (await user.getIdToken(true)) },
        });
        claim = await res.json().catch(() => ({}));
        if (res.ok) me = await getDoc(doc(db, "owners", user.uid));
      } catch (e) { /* يعرض الرسالة بالأسفل */ }
      if (me.data()?.role !== "admin") {
        const notVerified = claim.error === "email_not_verified";
        $("#main").innerHTML = notVerified
          ? `<div class="alert alert-warn">لتفعيل لوحة الأدمن أكّد بريدك الإلكتروني أولاً: افتح الرسالة التي وصلتك واضغط رابط التأكيد، ثم حدّث هذه الصفحة.</div>
             <button class="btn btn-primary" id="resend">إعادة إرسال رسالة التأكيد</button> <a class="btn btn-outline" href="/dashboard.html">العودة للوحة التحكم</a>`
          : `<div class="alert alert-error">هذه الصفحة لأدمن المنصة فقط.</div>
             <a class="btn btn-outline" href="/dashboard.html">العودة للوحة التحكم</a>`;
        $("#resend")?.addEventListener("click", () =>
          sendEmailVerification(user).then(() => toast("تم إرسال رسالة التأكيد ✅")).catch(onErr));
        return;
      }
    }
    renderNav();
    const listen = (col, key) => onSnapshot(collection(db, col), (s) => {
      const first = !state[key + "_ok"];
      state[key] = s.docs.map((d) => ({ id: d.id, ...d.data() }));
      state[key + "_ok"] = true;
      if (first) state.loaded += 1;
      render();
    }, onErr);
    listen("owners", "owners");
    listen("groups", "groups");
    listen("subscriptions", "subs");
    listen("payouts", "payouts");
    // التنبيهات منفصلة: لو تعذّر تحميلها ما توقف باقي اللوحة
    onSnapshot(collection(db, "notices"), (s) => {
      state.notices = s.docs.map((d) => ({ id: d.id, ...d.data() }));
      state.noticesOk = true;
      if (page() === "notices") render();
    }, (err) => { console.error(err); state.noticesErr = authErrorMessage(err); if (page() === "notices") render(); });
  });
}

function render() {
  if (state.loaded < 4) return;
  // لا نعيد رسم صفحات النماذج أثناء الكتابة فيها
  if ((page() === "accounts" && $("#newUserForm")) || (page() === "link" && $("#linkPanel")) || (page() === "codes" && $("#giftForm"))
    || (page() === "groups" && $("#durForm")) || (page() === "plans" && $("#plansForm"))
    || (page() === "notices" && $("#noticeForm"))) {
    if (page() === "link") checkLinked();
    return;
  }
  ({ overview, accounts, link, plans, notices, codes, owners, groups, subs, payouts })[page()]();
}

// ---------------------------------------------------------------------------
// أكواد الاشتراك المؤقتة (مجانية): كود جديد كل مرة، يُستخدم مرة واحدة داخل أي قروب مربوط
// ---------------------------------------------------------------------------
const GIFT_DURATIONS = [[7, "أسبوع"], [14, "أسبوعين"], [30, "شهر"], [60, "شهرين"], [90, "3 أشهر"], [120, "4 أشهر"], [180, "6 أشهر"], [365, "سنة"]];
const giftLabel = (days) => (GIFT_DURATIONS.find(([d]) => d === days) || [0, `${days} يوم`])[1];
let giftCodes = [];
let giftUnsub = null;
let lastGift = null;

function listenGiftCodes() {
  if (giftUnsub) return;
  giftUnsub = onSnapshot(query(collection(db, "redeemCodes"), where("kind", "==", "gift")), (s) => {
    giftCodes = s.docs.map((d) => ({ id: d.id, ...d.data() }))
      .sort((a, b) => (toDate(b.createdAt) || 0) - (toDate(a.createdAt) || 0));
    if (page() === "codes") drawGiftList();
  }, onErr);
}

const fmtGift = (c) => `${c.slice(0, 4)}-${c.slice(4)}`;

function codes() {
  listenGiftCodes();
  $("#main").innerHTML = `
    ${head("أكواد الاشتراك", "كود مؤقت لمرة واحدة: العضو يكتبه داخل أي قروب مربوط، والبوت يفعّل له اشتراك مجاني بالمدة اللي تختارها ولا تُحذف رسائله لين تخلص.")}
    <div class="panel">
      <form id="giftForm">
        <span class="field-title">⏳ مدة الاشتراك</span>${chips("gf_days", GIFT_DURATIONS, 30)}
        <button class="btn btn-primary" type="submit" style="margin-top:14px">🎟️ إنشاء كود جديد</button>
      </form>
      <div id="giftResult">${lastGift ? giftBox(lastGift) : ""}</div>
    </div>
    <div class="panel"><div class="panel-head"><h2>الأكواد اللي سويتها</h2></div><div id="giftList"></div></div>`;
  drawGiftList();
  bindGiftCopy();
  $("#giftForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const days = chipValue("gf_days") || 30;
    for (let i = 0; i < 3; i++) {
      const code = newLinkCode();
      try {
        await setDoc(doc(db, "redeemCodes", code), { kind: "gift", days, used: false, createdAt: serverTimestamp(), createdBy: state.user.uid });
        lastGift = { code, days };
        $("#giftResult").innerHTML = giftBox(lastGift);
        bindGiftCopy();
        toast("تم إنشاء الكود ✅");
        return;
      } catch (err) { if (i === 2) onErr(err); }
    }
  });
}

function giftBox({ code, days }) {
  return `<div class="link-box" style="margin-top:16px">
    <div class="panel-head"><h2>كود جديد — ${esc(giftLabel(days))}</h2></div>
    <div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap">
      <span class="code ltr" dir="ltr" id="giftCode" style="user-select:all;cursor:pointer" title="اضغط للنسخ">${fmtGift(code)}</span>
      <button class="btn btn-outline btn-sm" type="button" id="giftCopy">نسخ الكود</button></div>
    <p class="muted" style="margin-top:10px">أرسله للعضو، ويكتبه داخل القروب. الكود يُستخدم مرة واحدة فقط.</p></div>`;
}

function bindGiftCopy() {
  const copy = () => lastGift && navigator.clipboard?.writeText(fmtGift(lastGift.code)).then(() => toast("تم نسخ الكود"));
  $("#giftCopy")?.addEventListener("click", copy);
  $("#giftCode")?.addEventListener("click", copy);
}

function drawGiftList() {
  const box = $("#giftList");
  if (!box) return;
  box.innerHTML = giftCodes.length ? `<div class="table-wrap"><table>
    <thead><tr><th>الكود</th><th>المدة</th><th>الحالة</th><th>استخدمه</th><th>القروب</th><th>تاريخ الإنشاء</th></tr></thead>
    <tbody>${giftCodes.map((c) => `<tr><td class="ltr"><b>${fmtGift(c.id)}</b></td><td>${esc(giftLabel(c.days))}</td>
      <td>${c.used ? '<span class="badge badge-muted">مستخدم</span>' : '<span class="badge badge-good">متاح</span>'}</td>
      <td>${esc(c.usedByName || (c.usedBy ? String(c.usedBy) : "-"))}</td><td>${esc(c.groupTitle || "-")}</td>
      <td>${fmtDateTime(c.createdAt)}</td></tr>`).join("")}</tbody></table></div>`
    : '<div class="empty">لا توجد أكواد بعد</div>';
}

// ---------------------------------------------------------------------------
// الحسابات: الأدمن ينشئ حسابات أصحاب القروبات (اسم مستخدم + كلمة مرور)
// ---------------------------------------------------------------------------
const API = ((window.CLOUD_CONFIG || {}).apiBase || "").replace(/\/$/, "");
const USER_ERRORS = {
  weak_password: "كلمة المرور يجب أن تكون 6 أحرف على الأقل.",
  bad_username: "اسم المستخدم: 3 إلى 30 حرفاً إنجليزياً صغيراً أو أرقاماً (ويسمح بـ . _ -) ويبدأ بحرف أو رقم.",
  bad_name: "اكتب اسم صاحب الحساب.",
  username_taken: "اسم المستخدم مستخدم مسبقاً، اختر اسماً آخر.",
  admin_only: "هذه العملية للأدمن فقط.",
  not_found: "الحساب غير موجود.",
  bad_email: "الإيميل غير صحيح.",
};

async function adminUsers(payload) {
  const res = await fetch(`${API}/api/admin/users`, {
    method: "POST",
    headers: { "Content-Type": "application/json", Authorization: "Bearer " + (await state.user.getIdToken()) },
    body: JSON.stringify(payload),
  });
  const data = await res.json().catch(() => ({}));
  if (!res.ok) throw new Error(USER_ERRORS[data.error] || "تعذر تنفيذ العملية، حاول مرة أخرى.");
  return data;
}

const loginName = (o) => o.username || o.email || "";

function accounts() {
  const list = [...state.owners].sort((a, b) => (toDate(b.createdAt) || 0) - (toDate(a.createdAt) || 0));
  $("#main").innerHTML = `
    ${head("الحسابات", "التسجيل مغلق للعامة — أنشئ هنا حساب كل صاحب قروب (اسم مستخدم + كلمة مرور) وأرسلها له.")}
    <div class="two-col">
      <div class="panel"><div class="panel-head"><h2>➕ إنشاء حساب جديد</h2></div>
        <form id="newUserForm" autocomplete="off">
          <div class="field"><label for="nuName">اسم صاحب الحساب</label><input id="nuName" maxlength="80" required /></div>
          <div class="field"><label for="nuUser">اسم المستخدم (للدخول)</label><input id="nuUser" name="cloud-new-login" class="ltr" maxlength="30" placeholder="ahmed" autocomplete="off" autocapitalize="none" spellcheck="false" required /><small>حروف إنجليزية صغيرة وأرقام فقط</small></div>
          <div class="field"><label for="nuPass">كلمة المرور</label><input id="nuPass" name="cloud-new-secret" class="ltr" minlength="6" autocomplete="new-password" autocapitalize="none" spellcheck="false" required /><small>6 أحرف على الأقل — تظهر لك هنا كما هي</small></div>
          <div class="field"><label for="nuPhone">رقم الجوال (اختياري)</label><input id="nuPhone" class="ltr" maxlength="20" placeholder="05xxxxxxxx" /></div>
          <button class="btn btn-primary btn-block" type="submit">إنشاء الحساب</button>
        </form>
        <div id="nuResult"></div>
      </div>
      <div class="panel"><div class="panel-head"><h2>🔑 تغيير كلمة مرور</h2></div>
        <form id="pwForm" autocomplete="off">
          <div class="field"><label for="pwUser">الحساب</label><select id="pwUser" required>
            <option value="">— اختر الحساب —</option>
            ${list.map((o) => `<option value="${esc(o.id)}">${esc(o.name)} — ${esc(loginName(o))}</option>`).join("")}
          </select></div>
          <div class="field"><label for="pwNew">كلمة المرور الجديدة</label><input id="pwNew" name="cloud-reset-secret" class="ltr" minlength="6" autocomplete="new-password" autocapitalize="none" spellcheck="false" required /></div>
          <button class="btn btn-outline btn-block" type="submit">حفظ كلمة المرور</button>
        </form>
        <hr style="margin:18px 0;opacity:.2" />
        <div class="panel-head"><h2>✉️ تغيير الإيميل / اسم المستخدم</h2></div>
        <form id="emForm" autocomplete="off">
          <div class="field"><label for="emUser">الحساب</label><select id="emUser" required>
            <option value="">— اختر الحساب —</option>
            ${list.map((o) => `<option value="${esc(o.id)}">${esc(o.name)} — ${esc(loginName(o))}</option>`).join("")}
          </select></div>
          <div class="field"><label for="emNew">الإيميل أو اسم المستخدم الجديد</label><input id="emNew" name="cloud-new-email" class="ltr" autocomplete="off" autocapitalize="none" spellcheck="false" required /></div>
          <button class="btn btn-outline btn-block" type="submit">حفظ</button>
        </form>
      </div>
    </div>
    <div class="panel"><div class="panel-head"><h2>كل الحسابات (${list.length})</h2></div><div class="table-wrap"><table>
      <thead><tr><th>الاسم</th><th>اسم المستخدم / الإيميل</th><th>الجوال</th><th>النوع</th><th>القروبات</th><th>تاريخ الإنشاء</th></tr></thead>
      <tbody>${list.map((o) => `<tr><td><b>${esc(o.name)}</b></td><td class="ltr">${esc(loginName(o))}</td><td class="ltr">${esc(o.phone || "-")}</td>
        <td>${o.role === "admin" ? '<span class="badge badge-muted">أدمن</span>' : "صاحب قروب"}</td>
        <td>${state.groups.filter((g) => g.ownerUid === o.id).length}</td><td>${fmtDate(o.createdAt)}</td></tr>`).join("")
        || '<tr><td colspan="6" class="empty">لا توجد حسابات</td></tr>'}</tbody></table></div></div>`;

  $("#newUserForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector("button");
    btn.disabled = true;
    const username = normDigits($("#nuUser").value).replace(/\s+/g, "").toLowerCase();
    const password = normDigits($("#nuPass").value);
    try {
      await adminUsers({ action: "create", name: $("#nuName").value.trim(), username, password, phone: $("#nuPhone").value.trim() });
      $("#nuResult").innerHTML = `<div class="alert alert-ok">✅ تم إنشاء الحساب. أرسل له بيانات الدخول:<br/>
        الرابط: <span class="ltr">${esc(location.origin)}/auth.html</span><br/>اسم المستخدم: <b class="ltr">${esc(username)}</b><br/>كلمة المرور: <b class="ltr">${esc(password)}</b></div>`;
      e.target.reset();
      toast("تم إنشاء الحساب ✅");
    } catch (err) {
      $("#nuResult").innerHTML = `<div class="alert alert-error">${esc(err.message)}</div>`;
    }
    btn.disabled = false;
  });
  $("#emForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector("button");
    btn.disabled = true;
    try {
      const self = $("#emUser").value === state.user.uid;
      const r = await adminUsers({ action: "email", uid: $("#emUser").value, login: $("#emNew").value.trim() });
      e.target.reset();
      toast(`تم التغيير ✅ الدخول الآن بـ ${r.email}`);
      if (self) setTimeout(() => signOut(auth).then(() => location.replace("/auth.html")), 1500);
    } catch (err) { toast(err.message); }
    btn.disabled = false;
  });
  $("#pwForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const btn = e.target.querySelector("button");
    btn.disabled = true;
    try {
      await adminUsers({ action: "password", uid: $("#pwUser").value, password: normDigits($("#pwNew").value) });
      e.target.reset();
      toast("تم تغيير كلمة المرور ✅");
    } catch (err) { toast(err.message); }
    btn.disabled = false;
  });
}

// ---------------------------------------------------------------------------
// ربط قروب (للأدمن فقط): كود ربط باسم صاحب القروب المختار
// ---------------------------------------------------------------------------
const CODE_ALPHABET = "ABCDEFGHJKLMNPQRSTUVWXYZ23456789";
const CODE_TTL_MIN = 15;
let pendingLink = null; // { code, ownerUid, createdAt, knownGroups }
let linkTimer;

function newLinkCode() {
  const bytes = crypto.getRandomValues(new Uint8Array(8));
  return [...bytes].map((b) => CODE_ALPHABET[b % CODE_ALPHABET.length]).join("");
}

// ---------------------------------------------------------------------------
// أسعار الباقات لكل قروب
// ---------------------------------------------------------------------------
const planEntries = () => Object.entries(CFG.plans || {});

function priceInputs(prefix, current) {
  return planEntries().map(([key, p]) => `
    <div class="field" style="min-width:150px"><label for="${prefix}_${esc(key)}">${esc(p.name)} (${esc(p.label || p.days + " يوم")}) — ريال</label>
      <input id="${prefix}_${esc(key)}" type="number" inputmode="decimal" min="1" max="10000" step="any" class="ltr"
        placeholder="${esc(p.price)}" value="${current && current[key] != null ? esc(current[key]) : ""}" /></div>`).join("");
}

// يرجع {plan: سعر} للخانات المعبّأة فقط، أو null لو فيه سعر غير صحيح
function readPrices(prefix) {
  const out = {};
  for (const [key] of planEntries()) {
    const raw = normDigits($(`#${prefix}_${key}`)?.value || "").trim();
    if (!raw) continue;
    const n = Number(raw);
    if (!(n >= 1 && n <= 10000)) { toast("اكتب سعراً صحيحاً بين 1 و 10000 ريال"); return null; }
    out[key] = Math.round(n * 100) / 100;
  }
  return out;
}

// ---------------------------------------------------------------------------
// مدة ربط البوت بالقروب + التنبيه قبل الانتهاء
// ---------------------------------------------------------------------------
const MIN_DAY = 24 * 60;
const MONTH_NAMES = ["شهر", "شهرين", "3 أشهر", "4 أشهر", "5 أشهر", "6 أشهر", "7 أشهر", "8 أشهر", "9 أشهر", "10 أشهر", "11 شهر", "سنة"];
const DURATIONS = [
  [0, "♾️ بدون مدة"], [60, "ساعة"], [MIN_DAY, "يوم"], [7 * MIN_DAY, "أسبوع"],
  ...MONTH_NAMES.map((n, i) => [i === 11 ? 365 * MIN_DAY : (i + 1) * 30 * MIN_DAY, n]),
];
const WARN_OPTIONS = [[0, "بدون تنبيه"], [1, "يوم"], [2, "يومين"], [3, "3 أيام"], [4, "4 أيام"], [5, "5 أيام"], [7, "أسبوع"], [10, "10 أيام"], [14, "أسبوعين"]];

function chips(name, options, selected) {
  return `<div class="chips">${options.map(([v, label]) => `
    <label class="chip"><input type="radio" name="${name}" value="${v}" ${String(v) === String(selected) ? "checked" : ""}/><span>${esc(label)}</span></label>`).join("")}</div>`;
}
const chipValue = (name) => Number(document.querySelector(`input[name="${name}"]:checked`)?.value || 0);

function durationPicker(prefix, { duration = 0, warn = 3, durationTitle = "⏳ مدة تفعيل البوت في القروب" } = {}) {
  return `<span class="field-title">${durationTitle}</span>${chips(prefix + "_dur", DURATIONS, duration)}
    <span class="field-title">🔔 تنبيه في القروب قبل انتهاء المدة (يتكرر كل يوم حتى تنتهي)</span>${chips(prefix + "_warn", WARN_OPTIONS, warn)}`;
}

const durationLabel = (minutes) => (DURATIONS.find(([v]) => v === minutes) || [0, `${minutes} دقيقة`])[1];

function expiryText(g) {
  const exp = toDate(g.linkExpiresAt);
  if (!exp) return '<span class="badge badge-good">♾️ بدون مدة</span>';
  const left = exp - Date.now();
  if (left <= 0 || g.active === false) return `<span class="badge badge-bad">منتهي</span><span class="sub">${fmtDateTime(g.linkExpiresAt)}</span>`;
  const days = Math.floor(left / 86400000), hours = Math.floor((left % 86400000) / 3600000);
  const remain = days > 0 ? `باقي ${days} يوم` : `باقي ${hours} ساعة`;
  const warn = g.linkWarnDays ? `<span class="sub">🔔 تنبيه قبل ${g.linkWarnDays} يوم</span>` : "";
  return `<span class="badge ${days < (g.linkWarnDays || 3) ? "badge-warn" : "badge-good"}">${remain}</span><span class="sub">${fmtDateTime(g.linkExpiresAt)}</span>${warn}`;
}

const pricesText = (g) => planEntries().map(([key, p]) => {
  const custom = g.prices && g.prices[key] != null;
  return `<span class="sub">${esc(p.label || p.name)}: <b>${num(custom ? g.prices[key] : p.price)}</b> ر.س${custom ? "" : " <small class='muted'>(افتراضي)</small>"}</span>`;
}).join("");

// ---------------------------------------------------------------------------
// محرّر باقات القروب: إضافة / حذف / تعديل (الاسم، المدة بالأيام، السعر)
// ---------------------------------------------------------------------------
const MAX_PLANS = 6;

// باقات القروب كما يراها البوت: المخصصة إن وُجدت، وإلا الافتراضية بسعر القروب
function effectivePlans(g) {
  if (Array.isArray(g?.plans) && g.plans.length) return g.plans.map((p) => ({ ...p }));
  return planEntries().map(([key, p]) => ({ key, name: p.name, days: p.days, price: g?.prices?.[key] ?? p.price }));
}

function planRow(p) {
  return `<div class="plan-row" data-key="${esc(p.key || "")}" style="display:flex;gap:8px;flex-wrap:wrap;align-items:flex-end;margin-bottom:8px">
    <div class="field" style="flex:2;min-width:140px;margin:0"><label>اسم الباقة</label><input class="pl-name" maxlength="40" value="${esc(p.name || "")}" placeholder="الباقة الذهبية" /></div>
    <div class="field" style="flex:1;min-width:120px;margin:0"><label>نوع الباقة</label><select class="pl-type">
      <option value="days" ${p.ads ? "" : "selected"}>بالمدة (أيام)</option>
      <option value="ads" ${p.ads ? "selected" : ""}>بعدد الإعلانات</option></select></div>
    <div class="field" style="flex:1;min-width:90px;margin:0"><label class="pl-num-label">${p.ads ? "عدد الإعلانات" : "المدة (يوم)"}</label><input class="pl-num ltr" type="number" inputmode="numeric" min="1" max="${p.ads ? 1000 : 3650}" value="${esc((p.ads ?? p.days) ?? "")}" placeholder="${p.ads ? 3 : 30}" /></div>
    <div class="field" style="flex:1;min-width:90px;margin:0"><label>السعر (ريال)</label><input class="pl-price ltr" type="number" inputmode="decimal" min="1" max="10000" step="any" value="${esc(p.price ?? "")}" placeholder="50" /></div>
    <button type="button" class="btn btn-danger btn-sm pl-del" title="حذف الباقة">🗑️ حذف</button>
  </div>`;
}

function planEditor(prefix, plans) {
  return `<span class="field-title">📦 باقات الاشتراك لهذا القروب</span>
    <div id="${prefix}_plans">${plans.map(planRow).join("")}</div>
    <button type="button" class="btn btn-outline btn-sm" id="${prefix}_add">➕ إضافة باقة</button>
    <small class="muted" style="display:block;margin-top:6px">حتى ${MAX_PLANS} باقات. احذف اللي ما تبيها، أو خلّ باقة وحدة بس.</small>`;
}

function bindPlanEditor(prefix) {
  const box = $(`#${prefix}_plans`);
  if (!box) return;
  box.addEventListener("change", (e) => {
    const sel = e.target.closest(".pl-type");
    if (!sel) return;
    const row = sel.closest(".plan-row"), ads = sel.value === "ads", input = row.querySelector(".pl-num");
    row.querySelector(".pl-num-label").textContent = ads ? "عدد الإعلانات" : "المدة (يوم)";
    input.max = ads ? 1000 : 3650;
    input.placeholder = ads ? "3" : "30";
  });
  box.addEventListener("click", (e) => {
    const del = e.target.closest(".pl-del");
    if (!del) return;
    if (box.querySelectorAll(".plan-row").length <= 1) return toast("لازم تبقى باقة وحدة على الأقل");
    del.closest(".plan-row").remove();
  });
  $(`#${prefix}_add`)?.addEventListener("click", () => {
    if (box.querySelectorAll(".plan-row").length >= MAX_PLANS) return toast(`الحد الأقصى ${MAX_PLANS} باقات`);
    box.insertAdjacentHTML("beforeend", planRow({ key: "", name: "", days: "", price: "" }));
  });
}

// يرجع قائمة الباقات أو null إذا فيه خانة غلط
function readPlans(prefix) {
  const rows = [...document.querySelectorAll(`#${prefix}_plans .plan-row`)];
  const out = [];
  for (const row of rows) {
    const name = row.querySelector(".pl-name").value.trim();
    const isAds = row.querySelector(".pl-type").value === "ads";
    const n = Number(normDigits(row.querySelector(".pl-num").value));
    const price = Number(normDigits(row.querySelector(".pl-price").value));
    if (!name) { toast("اكتب اسم كل باقة"); return null; }
    if (isAds && !(Number.isInteger(n) && n >= 1 && n <= 1000)) { toast(`عدد إعلانات الباقة «${name}» لازم يكون رقم صحيح من 1 إلى 1000`); return null; }
    if (!isAds && !(Number.isInteger(n) && n >= 1 && n <= 3650)) { toast(`مدة الباقة «${name}» لازم تكون عدد أيام صحيح`); return null; }
    if (!(price >= 1 && price <= 10000)) { toast(`سعر الباقة «${name}» لازم يكون بين 1 و 10000 ريال`); return null; }
    const key = row.dataset.key || "p" + crypto.getRandomValues(new Uint32Array(1))[0].toString(36);
    out.push(isAds ? { key, name, ads: n, price: Math.round(price * 100) / 100 }
                   : { key, name, days: n, price: Math.round(price * 100) / 100 });
  }
  if (!out.length) { toast("لازم باقة وحدة على الأقل"); return null; }
  return out;
}

const plansText = (g) => effectivePlans(g).map((p) =>
  `<span class="sub">${esc(p.name)} — ${p.ads ? esc(adsLabel(p.ads)) : num(p.days) + " يوم"} — <b>${num(p.price)}</b> ر.س</span>`).join("");

function checkLinked() {
  if (!pendingLink) return;
  const fresh = state.groups.find((g) => g.ownerUid === pendingLink.ownerUid && !pendingLink.knownGroups.has(g.id));
  if (fresh) {
    toast(`✅ تم ربط القروب «${fresh.title || ""}» بنجاح`);
    pendingLink = null;
    lastLinked = fresh;
    link();
  }
}

function link() {
  const bot = CFG.botUsername;
  const owners = [...state.owners].sort((a, b) => String(a.name).localeCompare(String(b.name), "ar"));
  const pl = pendingLink;
  const left = pl ? CODE_TTL_MIN * 60 - Math.floor((Date.now() - pl.createdAt) / 1000) : 0;
  if (pl && left <= 0) pendingLink = null;
  const owner = pendingLink && state.owners.find((o) => o.id === pendingLink.ownerUid);

  $("#main").innerHTML = `
    ${head("ربط قروب", "ربط القروبات متاح للأدمن فقط. اختر حساب صاحب القروب ثم اربط القروب بالكود — إحصائيات القروب تظهر في حسابه.")}
    <div class="panel" id="linkPanel">
      <form id="linkForm" class="filters" style="align-items:flex-end">
        <div class="field" style="flex:1;min-width:220px"><label for="linkOwner">حساب صاحب القروب</label><select id="linkOwner" required>
          <option value="">— اختر الحساب —</option>
          ${owners.map((o) => `<option value="${esc(o.id)}" ${pendingLink?.ownerUid === o.id ? "selected" : ""}>${esc(o.name)} — ${esc(loginName(o))}</option>`).join("")}
        </select></div>
        <div style="flex-basis:100%">${durationPicker("lk")}</div>
        <button class="btn btn-primary" type="submit">🔗 إنشاء كود ربط</button>
      </form>
      <p class="muted" style="margin-top:6px">بعد الربط اضبط باقات القروب وأسعارها من صفحة «📦 الباقات» في أي وقت، بدون ما تعيد الربط.</p>
      ${lastLinked ? `<div class="alert alert-ok" style="margin-top:10px">✅ تم ربط القروب «${esc(lastLinked.title || "")}».
        <a class="btn btn-primary btn-sm" href="#plans" data-plans-for="${esc(lastLinked.id)}" style="margin-inline-start:8px">📦 اضبط باقاته الحين</a></div>` : ""}
      ${pendingLink ? `<div class="link-box">
        <div class="panel-head"><h2>كود الربط لحساب «${esc(owner?.name || "")}» — مدة التفعيل: ${esc(durationLabel(pendingLink.durationMinutes || 0))}</h2><span class="muted" id="countdown"></span></div>
        <div style="display:flex;gap:12px;align-items:center;flex-wrap:wrap"><span class="code ltr" id="linkCmd" dir="ltr" title="اضغط للنسخ" style="user-select:all;cursor:pointer">/link ${pendingLink.code}</span>
        <button class="btn btn-outline btn-sm" id="copyCode" type="button">نسخ الأمر</button></div>
        <ol class="link-steps">
          <li><b>الطريقة السريعة:</b> اضغط الزر واختر القروب — سيُضاف البوت مشرفاً ويتم الربط تلقائياً.<br/>
            ${bot ? `<a class="btn btn-primary btn-sm" style="margin-top:8px" target="_blank" rel="noopener" href="https://t.me/${encodeURIComponent(bot)}?startgroup=${pendingLink.code}&admin=delete_messages+pin_messages">➕ أضف البوت إلى القروب</a>` : ""}</li>
          <li><b>أو يدوياً:</b> أضف ${bot ? `<span class="ltr">@${esc(bot)}</span>` : "البوت"} للقروب، واجعله <b>مشرفاً</b> مع صلاحية <b>حذف الرسائل</b>.</li>
          <li>ثم أرسل داخل القروب: <code>/link ${pendingLink.code}</code></li>
          <li>الكود صالح ${CODE_TTL_MIN} دقيقة ولمرة واحدة.</li>
        </ol></div>` : ""}
    </div>`;

  $("#linkForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const ownerUid = $("#linkOwner").value;
    if (!ownerUid) return toast("اختر حساب صاحب القروب");
    const durationMinutes = chipValue("lk_dur");
    const warnDays = chipValue("lk_warn");
    for (let i = 0; i < 3; i++) {
      const code = newLinkCode();
      try {
        await setDoc(doc(db, "linkCodes", code), { ownerUid, createdAt: serverTimestamp(), durationMinutes, warnDays });
        pendingLink = { code, ownerUid, durationMinutes, createdAt: Date.now(), knownGroups: new Set(state.groups.filter((g) => g.ownerUid === ownerUid).map((g) => g.id)) };
        link();
        return;
      } catch (err) { if (i === 2) onErr(err); }
    }
  });
  const copyCmd = () => navigator.clipboard?.writeText(`/link ${pendingLink.code}`).then(() => toast("تم نسخ الأمر: /link " + pendingLink.code));
  $("#copyCode")?.addEventListener("click", copyCmd);
  $$("[data-plans-for]").forEach((a) => a.addEventListener("click", () => { plansFor = a.dataset.plansFor; lastLinked = null; }));
  $("#linkCmd")?.addEventListener("click", copyCmd);

  clearInterval(linkTimer);
  if (pendingLink) {
    const tick = () => {
      if (!pendingLink || page() !== "link") return clearInterval(linkTimer);
      const s = CODE_TTL_MIN * 60 - Math.floor((Date.now() - pendingLink.createdAt) / 1000);
      if (s <= 0) { pendingLink = null; clearInterval(linkTimer); link(); return; }
      const el = $("#countdown");
      if (el) el.textContent = `ينتهي خلال ${Math.floor(s / 60)}:${String(s % 60).padStart(2, "0")}`;
    };
    tick();
    linkTimer = setInterval(tick, 1000);
  }
}

function ownerRows() {
  return state.owners.map((o) => {
    const subs = state.subs.filter((s) => s.ownerUid === o.id);
    const pays = state.payouts.filter((p) => p.ownerUid === o.id);
    const S = summarize(subs, pays);
    return { o, S, groups: state.groups.filter((g) => g.ownerUid === o.id) };
  });
}

const head = (t, s, a = "") => `<div class="page-head"><div><h1>${t}</h1>${s ? `<p>${s}</p>` : ""}</div><div>${a}</div></div>`;

function overview() {
  const S = summarize(state.subs, state.payouts);
  const rows = ownerRows();
  const owed = rows.reduce((a, r) => a + Math.max(0, r.S.balance), 0);
  $("#main").innerHTML = `
    ${head("لوحة الأدمن", "كل المدفوعات تدخل حسابك في ميسر — هنا ترى كم تحوّل لكل صاحب قروب.")}
    <div class="stats">
      <div class="stat hero-stat"><span>المستحق لأصحاب القروبات</span><b>${sar(owed)}</b><small>إجمالي الأرصدة غير المحوّلة</small></div>
      <div class="stat"><span>إجمالي المبيعات</span><b>${sar(S.gross)}</b><small>${num(S.paid.length)} اشتراك مدفوع</small></div>
      <div class="stat"><span>عمولتك</span><b>${sar(S.commission)}</b><small>${CFG.commissionPercent || 0}% من كل اشتراك</small></div>
      <div class="stat"><span>تم تحويله</span><b>${sar(S.paidOut)}</b><small>${num(state.payouts.length)} تحويل</small></div>
      <div class="stat"><span>مشتركين نشطين</span><b>${num(S.activeUsers)}</b></div>
      <div class="stat"><span>أصحاب القروبات</span><b>${num(state.owners.length)}</b></div>
      <div class="stat"><span>القروبات المربوطة</span><b>${num(state.groups.filter((g) => g.active !== false).length)}</b></div>
      <div class="stat"><span>هذا الشهر</span><b>${num(S.monthCount)}</b><small>اشتراك</small></div>
    </div>
    <div class="two-col">
      <div class="panel"><div class="panel-head"><h2>المبيعات اليومية — آخر 30 يوم</h2><span class="muted">ر.س</span></div><div id="chart"></div></div>
      <div class="panel"><div class="panel-head"><h2>حسب الباقة</h2></div><div id="plans"></div></div>
    </div>`;
  renderDailyChart($("#chart"), state.subs, { valueKey: "amount", label: "المبيعات" });
  renderPlanBars($("#plans"), S.byPlan);
}

function owners() {
  const rows = ownerRows().sort((a, b) => b.S.balance - a.S.balance);
  $("#main").innerHTML = `
    ${head("أصحاب القروبات", "الرصيد = صافي أرباحه − ما حوّلته له.", '<button class="btn btn-outline" id="exp">⬇️ تصدير</button>')}
    <div class="panel"><div class="table-wrap"><table>
      <thead><tr><th>صاحب القروب</th><th>التواصل</th><th>الحساب البنكي</th><th>القروبات</th><th>نشط</th><th>المبيعات</th><th>صافي له</th><th>حُوّل</th><th>الرصيد</th><th></th></tr></thead>
      <tbody>${rows.map(({ o, S, groups }) => `<tr>
        <td><b>${esc(o.name)}</b>${o.role === "admin" ? ' <span class="badge badge-muted">أدمن</span>' : ""}<span class="sub ltr">${esc(loginName(o))}</span><span class="sub">منذ ${fmtDate(o.createdAt)}</span></td>
        <td><span class="ltr">${esc(o.phone || "-")}</span>${o.telegramUsername ? `<span class="sub ltr"><a href="https://t.me/${encodeURIComponent(o.telegramUsername)}" target="_blank" rel="noopener">@${esc(o.telegramUsername)}</a></span>` : ""}</td>
        <td>${o.iban ? `${esc(o.accountHolder || "")}<span class="sub">${esc(o.bankName || "")}</span><span class="sub ltr">${esc(o.iban)}</span>` : '<span class="badge badge-warn">غير مضاف</span>'}</td>
        <td>${groups.length}</td>
        <td>${num(S.activeUsers)}</td>
        <td>${sar(S.gross)}</td>
        <td>${sar(S.share)}</td>
        <td>${sar(S.paidOut)}</td>
        <td><b>${sar(S.balance)}</b></td>
        <td><button class="btn btn-primary btn-sm" data-pay="${esc(o.id)}" ${S.balance > 0 ? "" : "disabled"}>تسجيل تحويل</button></td>
      </tr>`).join("") || '<tr><td colspan="10" class="empty">لا يوجد أصحاب قروبات بعد</td></tr>'}</tbody>
    </table></div></div>`;
  $$("[data-pay]").forEach((b) => b.addEventListener("click", () => openPayout(b.dataset.pay)));
  $("#exp").addEventListener("click", () => downloadCSV("cloud-owners.csv", [
    ["الاسم", "الإيميل", "الجوال", "صاحب الحساب", "البنك", "IBAN", "المبيعات", "صافي له", "حُوّل", "الرصيد"],
    ...rows.map(({ o, S }) => [o.name, o.email, o.phone, o.accountHolder, o.bankName, o.iban, S.gross, S.share, S.paidOut, S.balance]),
  ]));
}

let payoutOwner = null;
function openPayout(uid) {
  const r = ownerRows().find((x) => x.o.id === uid);
  payoutOwner = uid;
  $("#poName").textContent = r.o.name;
  $("#poBank").textContent = r.o.iban ? `${r.o.accountHolder || ""} — ${r.o.bankName || ""} — ${r.o.iban}` : "⚠️ لم يضف بياناته البنكية بعد";
  $("#poAmount").value = r.S.balance > 0 ? r.S.balance : "";
  $("#poRef").value = "";
  $("#poNote").value = "";
  $("#payoutModal").classList.remove("hidden");
}
$("#poCancel").addEventListener("click", () => $("#payoutModal").classList.add("hidden"));
$("#payoutForm").addEventListener("submit", async (e) => {
  e.preventDefault();
  const amount = Math.round(Number($("#poAmount").value) * 100) / 100;
  if (!(amount > 0)) return toast("اكتب مبلغاً صحيحاً");
  try {
    await addDoc(collection(db, "payouts"), {
      ownerUid: payoutOwner, amount, reference: $("#poRef").value.trim(), note: $("#poNote").value.trim(),
      createdAt: serverTimestamp(), createdBy: state.user.uid,
    });
    $("#payoutModal").classList.add("hidden");
    toast("تم تسجيل التحويل ✅ وسيظهر لصاحب القروب فوراً");
  } catch (err) { onErr(err); }
});

let durEditFor = null;   // معرّف القروب الذي تُعدَّل مدة ربطه

// ---------------------------------------------------------------------------
// صفحة التنبيهات: الرسائل اللي ينزلها البوت في القروبات تلقائياً
// كل تنبيه: نصه، يتكرر كل كم ساعة (1-48)، لأي قروبات، ومثبّت أو لا. الجديد/المعدَّل ينرسل على طول.
// ---------------------------------------------------------------------------
const NOTICE_HOURS = [1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 18, 24, 30, 36, 42, 48];
function everyLabel(h) {
  h = Number(h) || 1;
  if (h === 1) return "كل ساعة";
  if (h === 2) return "كل ساعتين";
  if (h <= 10) return `كل ${h} ساعات`;
  if (h === 24) return "كل يوم";
  if (h === 48) return "كل يومين";
  return `كل ${h} ساعة`;
}
let noticeEdit = null; // null = ما فيه نموذج، "new" = إضافة، أو معرّف التنبيه المعدَّل

function noticeGroupsLabel(n) {
  if (!Array.isArray(n.groups)) return "كل القروبات";
  const names = n.groups.map((id) => state.groups.find((g) => g.id === String(id))?.title || id);
  return names.length ? names.join("، ") : "ولا قروب";
}

function noticeForm(n) {
  const isNew = !n;
  n = n || { text: "", everyHours: 1, groups: "all", pin: false, kind: "custom" };
  const picked = new Set(Array.isArray(n.groups) ? n.groups.map(String) : []);
  const groupsList = [...state.groups].filter((g) => g.active !== false)
    .sort((a, b) => String(a.title || "").localeCompare(String(b.title || ""), "ar"));
  return `<div class="panel" id="noticePanel"><div class="panel-head"><h2>${isNew ? "➕ تنبيه جديد" : "✏️ تعديل التنبيه"}</h2></div>
    <form id="noticeForm">
      <div class="field"><label for="ntText">نص التنبيه</label>
        <textarea id="ntText" rows="${Math.min(14, Math.max(4, String(n.text || "").split("\n").length + 1))}" maxlength="3500" required placeholder="اكتب التنبيه اللي ينزل في القروب">${esc(n.text || "")}</textarea>
        ${n.kind === "subscribe" ? '<small class="muted">يتضاف تحته تلقائياً باقات كل قروب بأسعارها وزر «✅ اشترك ✅».</small>' : ""}</div>
      <div class="filters" style="align-items:flex-end">
        <div class="field" style="min-width:180px"><label for="ntEvery">يتكرر</label><select id="ntEvery">
          ${NOTICE_HOURS.map((h) => `<option value="${h}" ${Number(n.everyHours) === h ? "selected" : ""}>${everyLabel(h)}</option>`).join("")}
        </select></div>
        <label style="display:flex;gap:8px;align-items:center;margin-bottom:12px"><span class="switch"><input type="checkbox" id="ntPin" ${n.pin ? "checked" : ""}/><span></span></span> تثبيت في القروب</label>
      </div>
      <span class="field-title">القروبات</span>
      <div class="chips">
        <label class="chip"><input type="radio" name="ntScope" value="all" ${Array.isArray(n.groups) ? "" : "checked"}/><span>كل القروبات</span></label>
        <label class="chip"><input type="radio" name="ntScope" value="some" ${Array.isArray(n.groups) ? "checked" : ""}/><span>قروبات محددة</span></label>
      </div>
      <div id="ntGroups" class="chips" style="margin-top:8px;${Array.isArray(n.groups) ? "" : "display:none"}">
        ${groupsList.map((g) => `<label class="chip"><input type="checkbox" value="${esc(g.id)}" ${picked.has(g.id) ? "checked" : ""}/><span>${esc(g.title || g.id)}</span></label>`).join("") || '<span class="muted">ما فيه قروبات مربوطة</span>'}
      </div>
      <div style="display:flex;gap:10px;margin-top:16px"><button class="btn btn-primary" type="submit">${isNew ? "📢 إضافة وإرسال الحين" : "💾 حفظ وإرسال الحين"}</button>
        <button class="btn btn-outline" type="button" id="ntCancel">إلغاء</button></div>
      <p class="muted" style="margin-top:6px">بعد الحفظ البوت يرسله للقروبات خلال دقيقة، وبعدها يكرره حسب المدة ويحذف النسخة السابقة كل مرة.</p>
    </form></div>`;
}

function notices() {
  const list = state.notices.filter((n) => !n.deleted)
    .sort((a, b) => (a.order ?? 99) - (b.order ?? 99) || (toDate(a.createdAt) || 0) - (toDate(b.createdAt) || 0));
  const editing = noticeEdit && noticeEdit !== "new" ? list.find((n) => n.id === noticeEdit) : null;
  if (noticeEdit && noticeEdit !== "new" && !editing) noticeEdit = null;
  const now = new Date();
  $("#main").innerHTML = `
    ${head("التنبيهات", "الرسائل اللي ينزلها البوت في القروبات تلقائياً. عدّل أي تنبيه أو أوقفه أو احذفه، أو أضف تنبيه جديد بمدته.",
      noticeEdit ? "" : '<button class="btn btn-primary" id="ntAdd">➕ إضافة تنبيه</button>')}
    ${state.noticesErr ? `<div class="alert alert-error">تعذر تحميل التنبيهات: ${esc(state.noticesErr)}</div>` : ""}
    ${noticeEdit ? noticeForm(editing) : ""}
    ${!state.noticesOk && !state.noticesErr ? '<div class="panel"><p class="empty">جاري التحميل…</p></div>' : ""}
    ${state.noticesOk && !list.length ? '<div class="panel"><p class="empty">ما فيه تنبيهات. اضغط «➕ إضافة تنبيه».</p></div>' : ""}
    ${list.map((n) => {
      const until = toDate(n.until);
      const expired = until && until <= now;
      const status = expired ? '<span class="badge badge-muted">انتهى</span>'
        : n.enabled === false ? '<span class="badge badge-warn">موقوف</span>' : '<span class="badge badge-good">شغّال</span>';
      return `<div class="panel">
        <div class="panel-head" style="flex-wrap:wrap;gap:8px"><h2>${n.kind === "subscribe" ? "⚠️ تنبيه الاشتراك" : "📢 تنبيه"}</h2>
          <div style="display:flex;gap:6px;flex-wrap:wrap;align-items:center">${status}
            <span class="badge badge-muted">${esc(everyLabel(n.everyHours))}</span>
            ${n.pin ? '<span class="badge badge-muted">📌 مثبّت</span>' : ""}
            <span class="badge badge-muted">${esc(noticeGroupsLabel(n))}</span>
            ${until ? `<span class="badge badge-muted">ينتهي ${esc(fmtDateTime(n.until))}</span>` : ""}</div></div>
        <div style="white-space:pre-wrap;line-height:1.8;background:rgba(0,0,0,.15);border-radius:10px;padding:12px">${esc(n.text || "")}</div>
        ${n.kind === "subscribe" ? '<small class="muted">+ باقات كل قروب وزر «✅ اشترك ✅» تلقائياً</small>' : ""}
        <div style="display:flex;gap:10px;margin-top:12px;align-items:center;flex-wrap:wrap">
          <label style="display:flex;gap:8px;align-items:center" title="إيقاف التنبيه مؤقتاً (تنحذف نسخته من القروبات)"><span class="switch"><input type="checkbox" data-nt-toggle="${esc(n.id)}" ${n.enabled === false ? "" : "checked"}/><span></span></span> ${n.enabled === false ? "موقوف" : "شغّال"}</label>
          <button class="btn btn-outline btn-sm" data-nt-edit="${esc(n.id)}">✏️ تعديل</button>
          <button class="btn btn-danger btn-sm" data-nt-del="${esc(n.id)}">🗑️ حذف</button>
        </div></div>`;
    }).join("")}`;

  $("#ntAdd")?.addEventListener("click", () => { noticeEdit = "new"; notices(); window.scrollTo(0, 0); });
  $$("[data-nt-edit]").forEach((b) => b.addEventListener("click", () => { noticeEdit = b.dataset.ntEdit; notices(); window.scrollTo(0, 0); }));
  const ref = (id) => doc(db, "notices", id);
  $$("[data-nt-toggle]").forEach((el) => el.addEventListener("change", async () => {
    try {
      await updateDoc(ref(el.dataset.ntToggle), { enabled: el.checked, updatedAt: serverTimestamp() });
      toast(el.checked ? "تم تشغيل التنبيه ✅ وينرسل خلال دقيقة" : "تم إيقاف التنبيه، وتنحذف نسخته من القروبات خلال دقيقة");
    } catch (err) { el.checked = !el.checked; onErr(err); }
  }));
  $$("[data-nt-del]").forEach((b) => b.addEventListener("click", async () => {
    const n = list.find((x) => x.id === b.dataset.ntDel);
    const warn = n?.kind === "subscribe" ? "\n\nتنبيه: هذا تنبيه الاشتراك اللي فيه الباقات وزر «اشترك»." : "";
    if (!confirm("حذف هذا التنبيه نهائياً؟ تنحذف آخر نسخة منه من القروبات." + warn)) return;
    try {
      await updateDoc(ref(b.dataset.ntDel), { deleted: true, updatedAt: serverTimestamp() });
      toast("تم حذف التنبيه 🗑️");
    } catch (err) { onErr(err); }
  }));
  if (!noticeEdit) return;
  $$('input[name="ntScope"]').forEach((r) => r.addEventListener("change", () => {
    $("#ntGroups").style.display = document.querySelector('input[name="ntScope"]:checked').value === "some" ? "" : "none";
  }));
  $("#ntCancel").addEventListener("click", () => { noticeEdit = null; notices(); });
  $("#noticeForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const text = $("#ntText").value.trim();
    if (!text) return toast("اكتب نص التنبيه");
    const some = document.querySelector('input[name="ntScope"]:checked').value === "some";
    const groups = some ? [...document.querySelectorAll("#ntGroups input:checked")].map((i) => i.value) : "all";
    if (some && !groups.length) return toast("اختر قروب واحد على الأقل");
    const data = { text, everyHours: Number($("#ntEvery").value), groups, pin: $("#ntPin").checked, updatedAt: serverTimestamp() };
    try {
      if (noticeEdit === "new") {
        const order = Math.max(10, ...state.notices.map((n) => Number(n.order) || 0)) + 1;
        const id = "n" + Date.now().toString(36) + crypto.getRandomValues(new Uint32Array(1))[0].toString(36);
        await setDoc(ref(id), { ...data, kind: "custom", enabled: true, order, createdAt: serverTimestamp() });
        toast("تمت إضافة التنبيه ✅ وينرسل للقروبات خلال دقيقة");
      } else {
        await updateDoc(ref(noticeEdit), data);
        toast("تم حفظ التنبيه ✅ وينرسل بالتعديل خلال دقيقة");
      }
      noticeEdit = null;
      notices();
    } catch (err) { onErr(err); }
  });
}
let plansFor = null;     // القروب المختار في صفحة الباقات
let lastLinked = null;   // آخر قروب انربط (لزر «اضبط باقاته»)

// ---------------------------------------------------------------------------
// صفحة الباقات: اختر القروب وعدّل باقاته (العدد، النوع: بالمدة أو بعدد الإعلانات، السعر) بدون إعادة ربط
// ---------------------------------------------------------------------------
function plans() {
  const ownerName = (uid) => state.owners.find((o) => o.id === uid)?.name || "-";
  const list = [...state.groups].sort((a, b) => String(a.title || "").localeCompare(String(b.title || ""), "ar"));
  if (!list.length) {
    $("#main").innerHTML = `${head("الباقات", "")}<div class="panel"><p class="empty">ما فيه قروبات مربوطة. اربط قروب أول من صفحة «🔗 ربط قروب».</p></div>`;
    return;
  }
  if (!list.some((g) => g.id === plansFor)) plansFor = list[0].id;
  const g = list.find((x) => x.id === plansFor);
  $("#main").innerHTML = `
    ${head("الباقات", "اختر القروب وعدّل باقاته: عددها ونوعها (بالمدة أو بعدد الإعلانات) وأسعارها. ما يحتاج تعيد ربط البوت.")}
    <div class="panel" id="plansPanel">
      <div class="field" style="max-width:420px"><label for="plansGroup">القروب</label><select id="plansGroup">
        ${list.map((x) => `<option value="${esc(x.id)}" ${x.id === plansFor ? "selected" : ""}>${esc(x.title || x.id)} — ${esc(ownerName(x.ownerUid))}${x.active === false ? " (البوت خارج القروب)" : ""}</option>`).join("")}
      </select></div>
      <form id="plansForm">
        ${planEditor("pp", effectivePlans(g))}
        <div style="display:flex;gap:10px;margin-top:14px"><button class="btn btn-primary" type="submit">💾 حفظ الباقات</button>
        <button class="btn btn-outline" type="button" id="plansReset">تراجع عن التعديل</button></div>
      </form>
      <p class="muted" style="margin-top:6px">التعديل يطلع للأعضاء في البوت والتذكير خلال دقيقة، والاشتراكات السابقة ما تتغير.<br/>
        <b>باقة بعدد الإعلانات:</b> كل رسالة من المشترك تنحسب إعلان (الألبوم إعلان واحد)، ولما يخلص رصيده لازم يشترك من جديد.</p>
    </div>
    <div class="panel"><div class="panel-head"><h2>باقات كل القروبات</h2></div><div class="table-wrap"><table>
      <thead><tr><th>القروب</th><th>صاحبه</th><th>الباقات</th><th></th></tr></thead>
      <tbody>${list.map((x) => `<tr${x.id === plansFor ? ' class="row-selected"' : ""}><td><b>${esc(x.title || "")}</b></td><td>${esc(ownerName(x.ownerUid))}</td>
        <td>${plansText(x)}</td><td><button class="btn btn-outline btn-sm" data-pick="${esc(x.id)}">تعديل</button></td></tr>`).join("")}</tbody>
    </table></div></div>`;
  $("#plansGroup").addEventListener("change", (e) => { plansFor = e.target.value; plans(); });
  $$("[data-pick]").forEach((b) => b.addEventListener("click", () => { plansFor = b.dataset.pick; plans(); window.scrollTo(0, 0); }));
  $("#plansReset").addEventListener("click", () => plans());
  bindPlanEditor("pp");
  $("#plansForm").addEventListener("submit", async (e) => {
    e.preventDefault();
    const list2 = readPlans("pp");
    if (list2 === null) return;
    try {
      await updateDoc(doc(db, "groups", plansFor), { plans: list2 });
      toast(`تم حفظ باقات «${g.title || ""}» ✅`);
      const local = state.groups.find((x) => x.id === plansFor);
      if (local) local.plans = list2;
      plans();
    } catch (err) { onErr(err); }
  });
}

function groups() {
  const ownerName = (uid) => state.owners.find((o) => o.id === uid)?.name || "-";
  const now = new Date();
  const durGroup = durEditFor && state.groups.find((g) => g.id === durEditFor);
  $("#main").innerHTML = `
    ${head("كل القروبات", `${state.groups.length} قروب`)}
    ${durGroup ? `<div class="panel" id="durPanel"><div class="panel-head"><h2>⏳ مدة الربط — ${esc(durGroup.title || "")}</h2></div>
      <p class="muted">الحالية: ${expiryText(durGroup)}</p>
      <form id="durForm">
        ${durationPicker("gd", { duration: -1, warn: durGroup.linkWarnDays ?? 3, durationTitle: "⏳ أضف مدة (تُضاف على المدة الحالية) أو اختر «بدون مدة»" })}
        <div style="display:flex;gap:10px;margin-top:14px"><button class="btn btn-primary" type="submit">حفظ</button>
        <button class="btn btn-outline" type="button" id="durCancel">إلغاء</button></div>
      </form></div>` : ""}
    <div class="panel"><div class="table-wrap"><table>
      <thead><tr><th>القروب</th><th>صاحبه</th><th>الحالة</th><th>البوت</th><th>مدة الربط</th><th>الباقات</th><th>الأعضاء</th><th>مشترك نشط</th><th>رسائل محذوفة</th><th>التذكير</th><th>تاريخ الربط</th><th></th></tr></thead>
      <tbody>${state.groups.map((g) => {
        const active = state.subs.filter((s) => String(s.groupId) === g.id && isActive(s, now)).length;
        const st = g.active === false ? '<span class="badge badge-bad">البوت خارج القروب</span>'
          : g.canDelete === false ? '<span class="badge badge-warn">بدون صلاحية حذف</span>' : '<span class="badge badge-good">يعمل</span>';
        return `<tr><td><b>${esc(g.title)}</b><span class="sub ltr">${esc(g.id)}</span></td><td>${esc(ownerName(g.ownerUid))}</td><td>${st}</td>
          <td><label class="switch" title="إيقاف البوت كاملاً في هذا القروب (لا حذف ولا تذكير ولا اشتراكات)"><input type="checkbox" data-subs="${esc(g.id)}" ${g.subscriptionsPaused ? "" : "checked"}/><span></span></label>
            <span class="sub">${g.subscriptionsPaused ? "موقوف" : "شغّال"}</span></td>
          <td>${expiryText(g)}${g.active === false ? "" : `<button class="btn btn-outline btn-sm" style="margin-top:6px" data-dur="${esc(g.id)}">تعديل المدة</button>`}</td>
          <td>${plansText(g)}<button class="btn btn-outline btn-sm" style="margin-top:6px" data-prices="${esc(g.id)}">تعديل الباقات</button></td>
          <td>${num(g.memberCount || 0)}</td><td>${num(active)}</td><td>${num(g.blockedMessages || 0)}</td>
          <td><label class="switch" title="رسالة التذكير كل ساعة"><input type="checkbox" data-remind="${esc(g.id)}" ${g.remindersEnabled !== false ? "checked" : ""}/><span></span></label></td>
          <td>${fmtDate(g.linkedAt)}</td>
          <td><button class="btn btn-danger btn-sm" data-unlink="${esc(g.id)}">فك الربط</button></td></tr>`;
      }).join("") || '<tr><td colspan="12" class="empty">لا توجد قروبات</td></tr>'}</tbody>
    </table></div></div>`;
  $$("[data-prices]").forEach((b) => b.addEventListener("click", () => { plansFor = b.dataset.prices; location.hash = "plans"; }));
  $$("[data-dur]").forEach((b) => b.addEventListener("click", () => { durEditFor = b.dataset.dur; groups(); window.scrollTo(0, 0); }));
  $("#durCancel")?.addEventListener("click", () => { durEditFor = null; groups(); });
  $("#durForm")?.addEventListener("submit", async (e) => {
    e.preventDefault();
    const g = state.groups.find((x) => x.id === durEditFor);
    const picked = document.querySelector('input[name="gd_dur"]:checked');
    const warn = chipValue("gd_warn");
    const update = { linkWarnDays: warn, lastLinkWarnAt: null };
    if (picked) {
      const minutes = Number(picked.value);
      if (minutes === 0) update.linkExpiresAt = null; // بدون مدة
      else {
        const current = toDate(g?.linkExpiresAt);
        const base = current && current > new Date() ? current : new Date();
        update.linkExpiresAt = new Date(base.getTime() + minutes * 60000);
      }
    }
    try {
      await updateDoc(doc(db, "groups", durEditFor), update);
      toast("تم حفظ مدة الربط ✅");
      durEditFor = null;
      groups();
    } catch (err) { onErr(err); }
  });
  $$("[data-subs]").forEach((el) => el.addEventListener("change", async () => {
    try {
      await updateDoc(doc(db, "groups", el.dataset.subs), { subscriptionsPaused: !el.checked });
      toast(el.checked ? "تم تشغيل البوت في القروب" : "تم إيقاف البوت في القروب (لا حذف ولا تذكير ولا اشتراكات)");
    } catch (err) { onErr(err); el.checked = !el.checked; }
  }));
  $$("[data-remind]").forEach((el) => el.addEventListener("change", async () => {
    try {
      await updateDoc(doc(db, "groups", el.dataset.remind), { remindersEnabled: el.checked });
      toast(el.checked ? "تم تشغيل رسالة التذكير" : "تم إيقاف رسالة التذكير");
    } catch (err) { onErr(err); el.checked = !el.checked; }
  }));
  $$("[data-unlink]").forEach((b) => b.addEventListener("click", () =>
    confirmBox("فك ربط القروب؟", "سيتوقف البوت عن حماية هذا القروب.", () => deleteDoc(doc(db, "groups", b.dataset.unlink)).then(() => toast("تم")).catch(onErr))));
}

function subs() {
  const ownerName = (uid) => state.owners.find((o) => o.id === uid)?.name || "-";
  $("#main").innerHTML = `
    ${head("كل الاشتراكات", "")}
    <div class="panel"><div class="filters"><input id="q" placeholder="🔍 بحث بالاسم أو المعرف أو القروب" value="${esc(state.q)}"/></div><div id="body"></div></div>`;
  const draw = () => {
    const q = state.q.toLowerCase();
    const rows = state.subs
      // «بانتظار الدفع» تظهر فقط خلال مهلة الدفع (30 دقيقة)، بعدها تُعتبر ملغاة
      .filter((s) => PAID.has(s.status) || (s.status === "pending" && Date.now() - (toDate(s.createdAt) || 0) < 30 * 60 * 1000))
      .filter((s) => !q || `${s.telegramName} ${s.telegramUsername} ${s.telegramUserId} ${s.groupTitle}`.toLowerCase().includes(q))
      .sort((a, b) => (toDate(b.paidAt || b.createdAt) || 0) - (toDate(a.paidAt || a.createdAt) || 0));
    $("#body").innerHTML = rows.length ? `<div class="table-wrap"><table>
      <thead><tr><th>العضو</th><th>القروب</th><th>صاحب القروب</th><th>الباقة</th><th>المبلغ</th><th>العمولة</th><th>تاريخ الدفع</th><th>الانتهاء</th><th>الحالة</th><th>رقم الفاتورة</th></tr></thead>
      <tbody>${rows.map((s) => `<tr><td><b>${esc(s.telegramName)}</b><span class="sub ltr">${s.telegramUsername ? "@" + esc(s.telegramUsername) : esc(s.telegramUserId)}</span></td>
        <td>${esc(s.groupTitle)}</td><td>${esc(ownerName(s.ownerUid))}</td><td>${esc(s.planName)}</td><td>${sar(s.amount)}</td><td>${sar(s.commission || 0)}</td>
        <td>${fmtDateTime(s.paidAt)}</td><td>${s.planAds ? esc(subEndText(s)) : fmtDate(s.endDate)}</td><td>${statusBadge(s)}</td><td class="ltr"><small>${esc(s.invoiceId || s.id)}</small></td></tr>`).join("")}</tbody></table></div>`
      : '<div class="empty">لا توجد اشتراكات</div>';
  };
  draw();
  $("#q").addEventListener("input", (e) => { state.q = e.target.value; draw(); });
}

function payouts() {
  const ownerName = (uid) => state.owners.find((o) => o.id === uid)?.name || "-";
  const list = [...state.payouts].sort((a, b) => (toDate(b.createdAt) || 0) - (toDate(a.createdAt) || 0));
  $("#main").innerHTML = `
    ${head("التحويلات", "كل التحويلات التي سجّلتها لأصحاب القروبات.")}
    <div class="panel"><div class="table-wrap"><table>
      <thead><tr><th>التاريخ</th><th>صاحب القروب</th><th>المبلغ</th><th>المرجع</th><th>ملاحظة</th><th></th></tr></thead>
      <tbody>${list.map((p) => `<tr><td>${fmtDateTime(p.createdAt)}</td><td>${esc(ownerName(p.ownerUid))}</td><td><b>${sar(p.amount)}</b></td>
        <td class="ltr">${esc(p.reference || "-")}</td><td>${esc(p.note || "")}</td><td><button class="btn btn-danger btn-sm" data-del="${esc(p.id)}">حذف</button></td></tr>`).join("")
        || '<tr><td colspan="6" class="empty">لا توجد تحويلات</td></tr>'}</tbody></table></div></div>`;
  $$("[data-del]").forEach((b) => b.addEventListener("click", () =>
    confirmBox("حذف التحويل؟", "سيُعاد المبلغ إلى رصيد صاحب القروب المستحق.", () => deleteDoc(doc(db, "payouts", b.dataset.del)).then(() => toast("تم الحذف")).catch(onErr))));
}

function confirmBox(title, text, onYes) {
  $("#confirmTitle").textContent = title;
  $("#confirmText").textContent = text;
  $("#confirmModal").classList.remove("hidden");
  const close = () => $("#confirmModal").classList.add("hidden");
  $("#confirmNo").onclick = close;
  $("#confirmYes").onclick = () => { close(); onYes(); };
}
