// Warns at the top of the page when the scan or the review has not run when it should have, so a
// stalled job is noticed the same day instead of a week later. Uses the NYSE calendar the jobs
// write to data/calendar.json; outside its range it falls back to weekdays.

const SCAN_LATE_AFTER = 11 * 60;   // a trading day's scan should be on the page by 11:00 New York
const REVIEW_LATE_AFTER = 9 * 60;  // and its review by 9:00 the next morning

function nyNow(date = new Date()) {
  const p = Object.fromEntries(new Intl.DateTimeFormat("en-CA", {
    timeZone: "America/New_York", year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).formatToParts(date).map((x) => [x.type, x.value]));
  return { today: `${p.year}-${p.month}-${p.day}`, mins: +p.hour * 60 + +p.minute };
}

const addDays = (d, n) => new Date(Date.parse(d + "T00:00:00Z") + n * 864e5).toISOString().slice(0, 10);

function sessionsBetween(after, until, sessions) {
  // trading days d with after < d <= until
  const set = new Set(sessions || []), first = sessions?.[0], last = sessions?.at(-1);
  const isSession = (d) => first && d >= first && d <= last ? set.has(d) : [1, 2, 3, 4, 5].includes(new Date(d + "T00:00:00Z").getUTCDay());
  const out = [];
  for (let d = addDays(after, 1); d <= until && out.length < 60; d = addDays(d, 1)) if (isSession(d)) out.push(d);
  return out;
}

// Returns [{level: "warn" | "bad", text}] for the given state; pure, so it can be checked with any clock.
function healthMessages({ sessions, lastScan, lastReview, today, mins, runUrl }) {
  const md = (d) => d.slice(5);
  const out = [];
  if (lastScan) {
    const missed = sessionsBetween(lastScan, mins >= SCAN_LATE_AFTER ? today : addDays(today, -1), sessions);
    const run = `<a href="${runUrl("daily.yml")}" target="_blank" rel="noopener">手动运行扫描</a>（打开后点右侧 Run workflow）`;
    if (missed.length === 1 && missed[0] === today) {
      out.push({ level: "warn", text: `今天（${md(today)}）的扫描还没跑，下面是 ${md(lastScan)} 的数据。GitHub 的定时任务经常迟到，之后的触发会自动补扫；着急的话可以${run}。` });
    } else if (missed.length) {
      out.push({ level: "bad", text: `已经有 ${missed.length} 个交易日没有扫描（最近一次是 ${md(lastScan)}，漏了 ${missed.map(md).join("、")}）。自动触发可能失效了：${run}，再看看 Actions 里最近的运行有没有报错。` });
    }
  }
  if (lastReview) {
    const until = mins >= REVIEW_LATE_AFTER ? addDays(today, -1) : addDays(today, -2);
    const missed = sessionsBetween(lastReview, until, sessions);
    const run = `<a href="${runUrl("dream.yml")}" target="_blank" rel="noopener">手动运行复盘</a>`;
    if (missed.length) {
      out.push({ level: missed.length === 1 ? "warn" : "bad", text: `${missed.map(md).join("、")} 的复盘还没跑（最近一次复盘的是 ${md(lastReview)}）。可以${run}，它会复盘最近一个收盘的交易日。` });
    }
  }
  return out;
}

(async () => {
  const box = document.getElementById("health");
  if (!box) return;
  const get = (u) => fetch(u, { cache: "no-store" }).then((r) => r.ok ? r.json() : null).catch(() => null);
  const [cal, dates, dream] = await Promise.all([get("data/calendar.json"), get("data/history/index.json"), get("data/dream.json")]);
  const owner = location.hostname.endsWith(".github.io") ? location.hostname.split(".")[0] : "aftershower";
  const repo = location.hostname.endsWith(".github.io") ? location.pathname.split("/")[1] : "sell-puter";
  const msgs = healthMessages({
    sessions: cal?.sessions, lastScan: dates?.[0], lastReview: dream?.date, ...nyNow(),
    runUrl: (wf) => `https://github.com/${owner}/${repo}/actions/workflows/${wf}`,
  });
  box.innerHTML = msgs.map((m) => `<div class="notice ${m.level}">${m.text}</div>`).join("");
})();
