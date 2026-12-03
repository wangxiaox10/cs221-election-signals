// Signup calendar (#27): the same rules as publish.py's blackout_windows / calendar_status, read
// from site/config.json. Signup is closed during each election blackout and after project_end.

// Offset of `tz` from UTC at `instant`, in milliseconds (positive east of Greenwich).
function tzOffsetMs(instant, tz) {
  const parts = new Intl.DateTimeFormat("en-US", {
    timeZone: tz, hourCycle: "h23", year: "numeric", month: "2-digit", day: "2-digit",
    hour: "2-digit", minute: "2-digit", second: "2-digit",
  }).formatToParts(instant);
  const p = Object.fromEntries(parts.map((x) => [x.type, Number(x.value)]));
  return Date.UTC(p.year, p.month - 1, p.day, p.hour, p.minute, p.second) - instant.getTime();
}

// The instant at which the wall clock in `tz` reads y-m-d h:mi (m is 1-based; d may overflow).
export function zoned(y, m, d, h, mi, tz) {
  const wall = Date.UTC(y, m - 1, d, h, mi);
  let t = wall - tzOffsetMs(new Date(wall), tz);
  t = wall - tzOffsetMs(new Date(t), tz);        // second pass settles DST-boundary days
  return new Date(t);
}

const hm = (s) => s.split(":").map(Number);
const ymd = (s) => s.slice(0, 10).split("-").map(Number);

// [{name, start, end}] as Dates: from `starts_days_before` days before each vote at `starts_at`
// to `ends_at` on vote day (Saturday 00:00 → Sunday 20:00 by default), local time.
export function blackoutWindows(cfg) {
  const b = cfg.blackout, [h0, m0] = hm(b.starts_at), [h1, m1] = hm(b.ends_at);
  return cfg.rounds.map((r) => {
    const [y, m, d] = ymd(r.vote_date);
    return {
      name: r.name,
      start: zoned(y, m, d - b.starts_days_before, h0, m0, cfg.timezone),
      end: zoned(y, m, d, h1, m1, cfg.timezone),
    };
  });
}

// When the final round's polls close and its result is out (the end of its blackout window):
// 2 May 2027 20:00 Paris. No digest is accepted or sent from then on (#30), whatever project_end says.
export function finalRoundClose(cfg) {
  return new Date(Math.max(...blackoutWindows(cfg).map((w) => w.end.getTime())));
}

export function projectEnd(cfg) {
  const [y, m, d] = ymd(cfg.project_end), [h, mi] = hm(cfg.project_end.slice(11, 16) || "00:00");
  return zoned(y, m, d, h, mi, cfg.timezone);
}

// {open: true} or {open: false, reason: "blackout" | "ended", round?, until?} at `now`.
export function signupState(now, cfg) {
  const end = projectEnd(cfg);
  if (now >= end) return { open: false, reason: "ended", end: end.toISOString() };
  for (const w of blackoutWindows(cfg)) {
    if (now >= w.start && now < w.end) {
      return { open: false, reason: "blackout", round: w.name, until: w.end.toISOString(), end: end.toISOString() };
    }
  }
  return { open: true, end: end.toISOString() };
}
