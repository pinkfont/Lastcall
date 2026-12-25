// Lastcall deadlines over a photo. The Lastcall app replaces the file in the Gist after each sync.
const DAY = 86400000;
const dayAt = (year, month, day) => Date.UTC(year, month - 1, day) / DAY;                                           // month: 1 to 12. dayAt(2026, 11, 31) is Dec 1
const FORMATS = new Map(), formatOf = (locale, options) => { const key = locale + JSON.stringify(options); if (!FORMATS.has(key)) FORMATS.set(key, new Intl.DateTimeFormat(locale, options)); return FORMATS.get(key); };   // each format is made 1 time: to make one is slow
const dayOf = (when, zone) => {   // NaN when there is no date: null, "", a text that is no date. Guard it, and show a dash
  if (typeof when === "string" && /^\d{4}-\d{2}-\d{2}([T ][\d:.]+)?$/.test(when)) return dayAt(+when.slice(0, 4), +when.slice(5, 7), +when.slice(8, 10));
  if (typeof when === "number" && Math.abs(when) < 1e7) return when;   // a day already
  const date = new Date(typeof when === "number" && when >= 1e9 && when < 4e9 ? when * 1000 : when ?? NaN), p = {};   // 1e9 to 4e9 are the seconds of 2001 to 2096. As ms they would be 5 weeks of 1970
  if (isNaN(date)) return NaN;
  for (const { type, value } of formatOf("en-US", { timeZone: zone, year: "numeric", month: "numeric", day: "numeric" }).formatToParts(date)) p[type] = +value;
  return dayAt(p.year, p.month, p.day);
};
const partsOf = day => { const d = new Date(day * DAY); return { year: d.getUTCFullYear(), month: d.getUTCMonth() + 1, n: d.getUTCDate(), weekday: d.getUTCDay() }; };   // weekday: 0 is Sunday
const sayDay = (day, locale, options = { weekday: "short", month: "short", day: "numeric" }) => formatOf(locale, { ...options, timeZone: "UTC" }).format(new Date(day * DAY));   // the weekday and the date from 1 number: "Sat, Nov 14"
const daysUntil = (when, now, zone) => dayOf(when, zone) - dayOf(now, zone);                                        // calendar days: 0 is today, 1 is tomorrow, below 0 is past
const count = (n, one, many = one + "s") => n + " " + (+n === 1 ? one : many);                                       // "1 day", "2 days", "0 days"
const daysFrom = (first, n) => Array.from({ length: n }, (_, i) => first + i);                                      // a forecast: daysFrom(dayOf(now, zone), 5)
const midnights = (now, n = 3) => Array.from({ length: n }, (_, i) => { const d = new Date(now); return { at: new Date(d.getFullYear(), d.getMonth(), d.getDate() + i + 1).getTime() + 1000, state: {} }; });
const weekOf = (day, firstWeekday = 0) => daysFrom(day - (partsOf(day).weekday - firstWeekday + 7) % 7, 7);         // the 7 days of the week that holds the day. firstWeekday: 0 Sunday, 1 Monday
const FULL = { maxWidth: "infinity", maxHeight: "infinity" };
const system = ({ ground = { light: "#FFFFFF", dark: "#1F1F1F" }, well = { light: "#F4F4F4", dark: "#2C2C2C" }, ink = { light: "#1A1A1A", dark: "#EFEFEF" }, gray = { light: "#1A1A1AB3", dark: "#EFEFEFB3" }, accent = ink, muted = { light: "#1A1A1A9E", dark: "#EFEFEF8C" } } = {}) => {
  const t = (s, font, weight, o = {}) => Text(String(s), { font, weight, color: ink, lineLimit: 1, ...o }), pill = (label, color, { icon, font = 15, ...o }) => HStack({ spacing: 6, clip: "capsule", ...o }, icon ? Icon(icon, { font: 17, weight: "semibold", color }) : null, t(label, font, "semibold", { color, padding: { trailing: icon ? 4 : 0 } }));
  return { ground, well, ink, gray, accent, muted, t, second: (s, font = 15, o = {}) => t(s, font, "regular", { color: gray, ...o }),
    main: (label, action, args, o) => Button({ action, args, hidden: o?.hidden }, pill(label, ground, { height: 40, padding: { horizontal: 16 }, background: ink, ...o, hidden: undefined })),
    quiet: (label, action, args, o) => Button({ action, args, hidden: o?.hidden }, pill(label, ink, { height: 32, padding: { horizontal: 12 }, border: { color: { color: ink, opacity: 0.2 }, width: 1 }, ...o, hidden: undefined })),
    round: (icon, label, action, args, o) => Button({ action, args, hidden: o?.hidden }, Icon(icon, { label, font: 17, color: gray, width: 32, height: 32, ...o, hidden: undefined })),
    tile: (name, o = {}) => Icon(name, { font: 20, color: accent, width: 36, height: 36, background: well, cornerRadius: 12, ...o }),
    hero: (label, value, font = 34, o = {}) => VStack({ align: "leading", spacing: 2 }, t(label, 15, "regular", { color: gray }), t(value, font, "bold", { contentTransition: "numericText", accentable: true, ...o })),
    pair: (title, line, font = 15, o = {}) => VStack({ align: "leading", spacing: font > 13 ? 6 : 4, maxWidth: "infinity", frameAlign: "leading" }, t(title, font, "semibold", o), line ? t(line, font, "regular", { color: gray, ...o }) : null),
    chip: (value, font = 15, o = {}) => t(value, font, "bold", { color: ground, background: accent, cornerRadius: 10, height: 36, padding: { horizontal: 8 }, ...o }),
    box: (o, ...kids) => VStack({ align: "leading", spacing: 6, padding: 12, background: well, cornerRadius: 16, ...o }, kids),
    root: { containerBackground: { linear: [ground, ground] }, tint: accent, color: ink, lineGap: 3, padding: 4, ...FULL } }; };


const { gray, t, second, root } = system({ ground: { light: "#6F92A5", dark: "#26404F" }, well: { light: "#4A6B7C", dark: "#1C313D" }, ink: { light: "#FFFFFF", dark: "#FFFFFF" }, gray: { light: "#FFFFFFF0", dark: "#FFFFFFC2" }, accent: { light: "#FFCBC7", dark: "#FFCBC7" } });
const LEFT = { maxWidth: "infinity", frameAlign: "leading" }, HOUR = 3600000, EVERY = 30, STALE = 48 * HOUR;
const CALM = { fill: "#FFCBC7", on: "#4A1622" }, SOON = { fill: "#FFC53D", on: "#3A2200" }, URGENT = { fill: "#FF9486", on: "#3A0703" };   // the sign's color: far off, 3 days or less, 1 day or less or late
const GLASS = "#06202F61";
// With no photo in the Gist the widget draws this sky.
const SKY = { linear: [{ light: "#4F7085", dark: "#1A2E3B" }, { light: "#66899C", dark: "#26404F" }, { light: "#7C9DAA", dark: "#36535F" }], from: "top", to: "bottom" };
const cloud = (x, y, width, height, turn, opacity) => Ellipse({ fill: { light: "#FFFFFF", dark: "#FFFFFF59" }, width, height, rotation: turn, opacity, blur: 9, offset: { x, y } });
const sky = (W, H) => [Rectangle({ fill: "clear", width: W, height: H }), cloud(W * 0.3, H * 0.03, W * 0.6, H * 0.12, 8, 0.34), cloud(-W * 0.1, H * 0.6, W * 0.5, H * 0.1, 14, 0.3), cloud(W * 0.55, H * 0.82, W * 0.55, H * 0.12, -10, 0.36)];
// The person's photo, from the link that Lastcall puts in the Gist: { url, width, height, x, y }. x and y (0 to 1) say where its subject is.
const photoOf = p => (p && str(p.url).startsWith("https://i.ibb.co/") && p.width > 0 && p.height > 0 ? { url: p.url, ratio: p.width / p.height, x: p.x >= 0 && p.x <= 1 ? p.x : 0.5, y: p.y >= 0 && p.y <= 1 ? p.y : 0.5 } : null);
// It covers W x H and is moved so that its subject stands in the middle of the part that the box leaves free, as far as the photo reaches.
const photo = (p, W, H, full, zoom, middle) => { const width = Math.round(Math.max(W * zoom, H * p.ratio)), height = Math.round(width / p.ratio), move = (at, size, room, to) => Math.round(Math.max(0, Math.min(size - room, at * size - to))), left = move(p.x, width, W, middle), top = move(p.y, height, H, H / 2);
  return Image(p.url, { mode: "fill", width, height, margin: { leading: -left, trailing: left + W - width, top: -top, bottom: top + full - height }, label: "Background photo" }); };
const glass = (x, y, width, height, content, pad = 12) => ZStack({ width, height, background: GLASS, cornerRadius: "concentric", align: "topLeading", offset: { x, y } }, VStack({ align: "leading", spacing: 0, padding: { horizontal: pad, vertical: pad > 8 ? 7 : 8 }, ...FULL, frameAlign: "topLeading" }, content));
const WARN = { light: "#FFE6A3", dark: "#FFC53D" };   // amber words on the panel
const DEADLINES = "PASTE_THE_LINK_THAT_GIST_BAT_PRINTS";
const settingsOf = ctx => ctx.settings ?? Object.fromEntries(Object.entries(widget.settings).map(([key, s]) => [key, s.default]));
const str = v => (typeof v === "string" ? v : "");
const itemOf = e => ({ id: str(e.id), mod: str(e.module), title: (str(e.title) || "Untitled").replace(/^AY\d+ Sem \d\s+[A-Z]\d{3}\s+/, "").replace(/\(Team Submission\)/i, "(Team)").replace(/\s+Folder$/, ""), due: Date.parse(str(e.due)), done: e.done === true, closes: e.closes === true });
const when = (x, ctx) => sayDay(dayOf(x.due, ctx.timeZone), ctx.locale, { month: "short", day: "numeric" });
// How far off a deadline is, as a number and its unit. Below 24 hours it counts in hours.
const gap = (x, ctx) => { const ms = x.due - ctx.now, late = ms < 0, days = Math.abs(daysUntil(x.due, ctx.now, ctx.timeZone)), h = Math.floor(Math.abs(ms) / HOUR);
  const [n, unit] = h >= 24 && days ? [days, days === 1 ? "day" : "days"] : [h || "<1", h > 1 ? "hours" : "hour"];
  return { late, n: String(n), unit, tone: late || ms < DAY ? URGENT : days <= 3 ? SOON : CALM, label: late ? "Late by" : x.closes ? "Closes in" : "Due in" }; };
const view = ctx => { const o = settingsOf(ctx), open = ctx.state.items.filter(x => !x.done), late = o.showOverdue ? open.filter(x => x.due < ctx.now) : [], next = open.filter(x => x.due >= ctx.now), lead = next[0] || late[late.length - 1];
  return { late, next, lead, all: [...late, ...next], done: o.showCompleted ? ctx.state.items.filter(x => x.done).length : 0 }; };
const warning = ctx => { const y = ctx.state.sync; if (!y) return null;
  if (y.check === "expired" || y.check === "not_logged_in") return ["Log in", "POLITEMall login expired"];
  return ctx.now - y.at > STALE ? ["Sync old", "Last synced " + sayDay(dayOf(y.at, ctx.timeZone), ctx.locale, { month: "short", day: "numeric" })] : null; };
const named = x => (x.mod ? x.mod + ": " : "") + x.title;

widget = {
  layout: 2,
  settings: { showOverdue: { title: "Show overdue", type: "toggle", default: true }, showCompleted: { title: "Show completed", type: "toggle", default: true } },
  initialState: { items: [], sync: null, at: 0, photo: null }, refreshMinutes: EVERY,
  leftOut: { small: ["refresh"] },
  async load(ctx) {
    const r = await fetch(DEADLINES);
    if (!r.ok) throw new Error("Deadlines: " + r.status);
    const d = await r.json();
    if (!d || !Array.isArray(d.items)) throw new Error("Deadlines came in another shape");
    ctx.state.items = d.items.map(itemOf).filter(x => x.id && x.due > 0).sort((a, b) => a.due - b.due).slice(0, 60);
    ctx.state.sync = Date.parse(d.synced) > 0 ? { at: Date.parse(d.synced), check: str(d.submissions) } : null;
    ctx.state.at = ctx.now;
    if (d.photo !== undefined) ctx.state.photo = photoOf(d.photo);   // a file with no photo field comes from an older Lastcall: keep the photo
  },
  // A picture at each of the next midnights, and each hour on the last day of a deadline.
  timeline(ctx) { const out = midnights(ctx.now, 2), next = ctx.state.items.find(x => !x.done && x.due > ctx.now);
    if (next) for (let h = 24; h >= 0; h--) { const at = next.due - h * HOUR + 1000; if (at > ctx.now && at < ctx.now + 6 * HOUR) out.push({ at, state: {} }); }
    return out.sort((a, b) => a.at - b.at); },
  relevantNow(ctx) { return ctx.state.items.some(x => !x.done && x.due > ctx.now && x.due - ctx.now < DAY); },
  actions: { async refresh(ctx) { await widget.load(ctx); } },
  extraWide: ctx => widget.render(ctx),
  lockScreen: {
    circular: ctx => { const { lead } = view(ctx); if (!lead) return Icon("check", { font: 28, weight: "bold", label: "Nothing due" }); const g = gap(lead, ctx);
      return VStack({ spacing: 0 }, Text(g.n, { font: 24, weight: "bold", lineLimit: 1, minScale: 0.6 }), Text(g.late ? "late" : g.unit, { font: 12, lineLimit: 1 })); },
    rectangular: ctx => { const { lead, late } = view(ctx), g = lead && gap(lead, ctx), L = { font: 15, lineLimit: 1 };
      return VStack({ align: "leading", spacing: 0, ...LEFT }, Text(g ? g.label + " " + g.n + " " + g.unit : "Nothing due", { ...L, weight: "semibold" }), Text(lead ? lead.title : "Lastcall", { ...L, minScale: 0.65 }), lead ? Text(late.length && !g.late ? late.length + " overdue" : lead.mod, { ...L, minScale: 0.65, color: "secondary" }) : null); },
    inline: ctx => { const { lead } = view(ctx), g = lead && gap(lead, ctx); return Text(g ? (g.late ? "Work late by " : "Deadline in ") + g.n + " " + g.unit : "No deadlines"); },
  },
  render(ctx) {
    const f = ctx.family, W = ctx.width, H = ctx.height, s = ctx.state, small = f === "small", large = f === "large", medium = f === "medium", wide = f === "extraWide", xl = f === "extraLarge", v = view(ctx), warn = warning(ctx);
    const base = { ...root, color: "#FFFFFF", design: "rounded", containerBackground: s.photo ? { light: "#7A9AA9", dark: "#26404F" } : SKY, fullBleed: true, padding: 0, align: "topLeading" };
    const refresh = Button({ action: "refresh" }, Icon("arrow-clockwise", { label: "Refresh", font: 17, color: gray, width: 32, height: 32, frameAlign: "trailing" }));
    // Where the photo and the box stand in each size: the photo's height, its zoom, the middle of the free part, then the box's x, y, width, height.
    const [ph, zoom, middle, bx, by, bw, bh] = small ? [H, 1, (W - 108) / 2, W - 108, 8, 100, H - 16] : medium ? [H, 1.15, (W - 166) / 2, W - 166, 8, 158, H - 16] : wide ? [H, 1, (W - 308) / 2, W - 308, 12, 296, H - 24] : xl ? [Math.round(W / 1.5), 1, W / 2, 8, 188, W - 16, H - 196] : [H, 1, (W - 220) / 2, W - 220, 8, 212, H - 16];
    const scene = (content, extra) => ZStack(base, s.photo ? photo(s.photo, W, ph, H, zoom, middle) : sky(W, H), glass(bx, by, bw, bh, content, small || medium ? 8 : large ? 10 : 12), extra);
    const corner = Button({ action: "refresh", offset: { x: 12, y: H - 48 } }, Icon("arrow-clockwise", { label: "Refresh", font: 17, color: "#FFFFFF", width: 36, height: 36, background: "#06202F80", clip: "circle" }));
    const tone = k => (k === URGENT ? "#FFDDD6" : k === SOON ? WARN.light : CALM.fill), fs = small ? 11 : 12;
    if (!v.lead) { const [big, note] = s.at ? ["All clear", v.done ? count(v.done, "task") + " done" : "Nothing due"] : ctx.loadError ? ["No data now", "Not loaded"] : ["Deadlines", "One moment"];
      return scene(VStack({ align: "leading", spacing: 4, ...FULL, frameAlign: "bottomLeading" }, small ? null : refresh, Spacer({ minLength: 0 }), second(note, 13), t(big, 17, "bold", { accentable: true, minScale: 0.7 }))); }
    const x = v.lead, far = y => { const k = gap(y, ctx); return k.n + " " + k.unit + (k.late ? " late" : ""); };
    const alert = warn ? warn[0] : v.late.length && !gap(x, ctx).late ? v.late.length + " late" : "";
    const order = [x, ...v.late.filter(y => y !== x), ...v.next.filter(y => y !== x)].slice(0, 40);

    if (small || medium) {   // 1 deadline a page, with its place in the row: 1/20
      const page = (y, i) => { const k = gap(y, ctx), place = t(i + 1 + "/" + order.length, fs, "semibold", { color: gray, fixedSize: true, monospacedDigit: true }),
        left = t(far(y), small && k.late ? 15 : small || k.late ? 20 : 28, "bold", { color: tone(k.tone), height: small ? 24 : 34, minScale: 0.7, contentTransition: "numericText", accentable: true, ...LEFT });
        return VStack({ align: "leading", spacing: 0, height: small ? bh - 40 : bh - 48, ...LEFT }, small ? place : null, small ? left : HStack({ spacing: 4, ...LEFT }, left, place),
        t(y.mod || "Deadline", fs, "bold", { lineLimit: small ? 2 : 1, minScale: small ? 0.75 : 0.65, lineGap: 0, textAlign: "leading", ...LEFT }),
        small && warn ? t(warn[0], fs, "semibold", { color: WARN.light, ...LEFT }) : null,
        t(y.title, fs, "regular", { lineLimit: small ? (warn ? 3 : 4) : 3, minScale: 0.7, lineGap: 0, textAlign: "leading", ...LEFT })); };
      const pages = List({ id: "due", spacing: 0 }, small ? null : Header({ height: 32 }, t(alert || "Due in", 12, "semibold", { color: alert ? WARN.light : gray, minScale: 0.7, ...LEFT })), order.map(page));
      return scene(pages, small ? null : corner); }

    const rh = large ? 53 : xl ? 48 : 50, rows = xl ? 5 : 4;
    const row = y => { const k = gap(y, ctx); return VStack({ align: "leading", spacing: large ? 2 : 4, height: rh, ...LEFT }, t(y.title, large ? 12 : 13, "semibold", { lineLimit: large ? 2 : 1, minScale: large ? 0.8 : 0.62, lineGap: 0, textAlign: "leading", ...LEFT }),
      t((large ? k.n + k.unit[0] + (k.late ? " late" : "") : far(y)) + (k.late || large ? "" : " · " + when(y, ctx)) + " · " + y.mod, large ? 12 : 13, k.tone === CALM ? "regular" : "semibold", { color: k.tone === CALM ? gray : WARN.light, minScale: 0.85, ...LEFT })); };
    const g = gap(x, ctx), rest = order.slice(1);
    const hero = VStack({ align: "leading", spacing: 0, ...LEFT }, wide ? second(g.label, 13) : null, t(g.n + " " + g.unit, 28, "bold", { color: tone(g.tone), contentTransition: "numericText", accentable: true }), t(named(x), 13, "semibold", { lineLimit: large ? 3 : 2, minScale: 0.8, lineGap: 1, textAlign: "leading", ...LEFT }));
    const head = warn ? (warn[0] === "Log in" ? "Login expired" : "Sync is old") : rest.length ? rest.length + " more" + (v.done && !large ? ", " + v.done + " done" : "") : "No more";
    return scene([hero, Spacer({ minLength: 0 }), ZStack({ align: "topTrailing", maxWidth: "infinity", height: 32 + rh * rows }, List({ id: "due", spacing: 0 }, Header({ height: 32, padding: { trailing: 32 } }, t(head, 15, "semibold", { minScale: 0.7, color: warn ? WARN.light : "#FFFFFF", ...LEFT })), rest.map(row)), refresh)]);
  },
};
