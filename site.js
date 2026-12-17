/* Shared helpers and the top navigation for every page. */
(function () {
  var Site = {};
  Site.HEX = {dY: "#1f4e9c", dN: "#8fb4e8", rY: "#b21f1f", rN: "#eba0a0", iY: "#5b2a86", iN: "#b99ad6", P: "#8a8a8a", VAC: "#ffffff"};

  Site.esc = function (s) {
    return String(s == null ? "" : s).replace(/[&<>"]/g, function (c) {
      return {"&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;"}[c];
    });
  };
  Site.ordinal = function (n) {
    var v = n % 100, s = (v >= 11 && v <= 13) ? "th" : ({1: "st", 2: "nd", 3: "rd"}[n % 10] || "th");
    return n + s;
  };
  Site.fmtDate = function (d) {
    if (!d) return "";
    var m = /^(\d{4})-(\d\d)-(\d\d)/.exec(d), t = m ? new Date(+m[1], +m[2] - 1, +m[3]) : new Date(d);
    return isNaN(t) ? d : t.toLocaleDateString(undefined, {year: "numeric", month: "short", day: "numeric"});
  };
  Site.json = async function (path) {
    var r = await fetch(path, {cache: "no-cache"});
    if (!r.ok) throw new Error("HTTP " + r.status);
    return r.json();
  };
  Site.qs = function () { return new URLSearchParams(location.search); };
  Site.chamberName = function (c) { return c === "senate" ? "Senate" : "House"; };
  Site.voteHref = function (ch, cg, ss, roll) { return "vote.html#" + ch + "-" + cg + "-" + ss + "-" + roll; };
  Site.memberHref = function (id, cg) { return "member.html?id=" + encodeURIComponent(id) + (cg ? "&congress=" + cg : ""); };

  var BT = {HR: "house-bill", S: "senate-bill", HRES: "house-resolution", SRES: "senate-resolution",
    HJRES: "house-joint-resolution", SJRES: "senate-joint-resolution",
    HCONRES: "house-concurrent-resolution", SCONRES: "senate-concurrent-resolution"};
  Site.billType = BT;
  Site.billUrl = function (type, number, congress) {
    var t = BT[String(type || "").toUpperCase().replace(/[.\s]/g, "")];
    return t ? "https://www.congress.gov/bill/" + Site.ordinal(congress) + "-congress/" + t + "/" + number : null;
  };
  Site.billLink = function (j) {
    if (j.billUrl && /^https:\/\//.test(j.billUrl)) return j.billUrl;
    var m = (j.bill || "").match(/^([A-Za-z]+)\s*(\d+)(?:-\d+)?$/);
    if (!m) return null;
    if (m[1].toUpperCase() === "PN") return "https://www.congress.gov/nomination/" + Site.ordinal(j.congress) + "-congress/" + m[2];
    return Site.billUrl(m[1], m[2], j.congress);
  };
  Site.resultPill = function (r) {
    var t = String(r || "").toLowerCase();
    if (!t) return null;
    if (/fail|not agreed|reject|defeat|not sustained|not passed|not invoked|not confirmed|lost/.test(t)) return {text: "FAILED", c: "n", known: true};
    if (/pass|agreed|adopt|sustain|confirm|concur|approv|invoked|upheld/.test(t)) return {text: "PASSED", c: "y", known: true};
    return {text: String(r).toUpperCase(), c: "g", known: false};
  };

  Site.congresses = function () {
    if (!Site._c) Site._c = Site.json("data/congresses.json").catch(function () { return null; });
    return Site._c;
  };

  /* Top navigation: Votes and Members tabs, each with a dropdown. */

  /* ---- Live House vote strip: tally from the DomeWatch public data API (shown only while a vote is open) ---- */
  Site.live = async function () {
    if (document.getElementById("livestrip")) return;
    /* the House live box shows only on the front page and the House votes list (there is no Senate floor source yet) */
    var pg = (location.pathname.split("/").pop() || "index.html").toLowerCase();
    var isHome = pg === "" || pg === "index.html", isVotes = pg === "votes.html";
    if (!isHome && !(isVotes && Site.qs().get("chamber") !== "senate")) return;
    var nav = document.getElementById("nav");
    if (!nav) return;
    // data/live.json holds {"file": "https://live.yourdomain.com/floor.json"} or {"url": "https://your-worker.workers.dev"}. DomeWatch does not allow
    // browsers to call it directly (CORS), so the live box needs that small proxy; without it nothing is shown.
    var cfg = null;
    try { cfg = await Site.json("data/live.json"); } catch (e) {}
    var LIVE_URL = window.LIVE_URL || (cfg && cfg.file ? String(cfg.file) : (cfg && cfg.url ? String(cfg.url).replace(/\/+$/, "") + "/floor" : ""));
    if (!LIVE_URL) return;
    /* Optional second Worker route /clerk?date=YYYYMMDD returns the House Clerk's floor XML for that day (the Clerk's site cannot be read by browsers directly). */
    var CLERK_URL = cfg && cfg.url ? String(cfg.url).replace(/\/+$/, "") + "/clerk" : "";
    var box = document.createElement("div");
    box.id = "livestrip"; box.className = "live"; box.style.display = "none";
    nav.parentNode.insertBefore(box, nav.nextSibling);
    /* The banner is redrawn every second while a vote has a timer. Skip the redraw when nothing changed, and keep the scroll position of the
       expanded floor summary when something did, so the list does not jump back to the top. */
    (function () {
      var raw = Object.getOwnPropertyDescriptor(Element.prototype, "innerHTML"), prev = "";
      Object.defineProperty(box, "innerHTML", {
        get: function () { return raw.get.call(box); },
        set: function (h) {
          if (h === prev && box.firstChild) return;
          prev = h;
          var old = box.querySelector(".clall"), top = old ? old.scrollTop : 0;
          raw.set.call(box, h);
          var nw = box.querySelector(".clall"); if (nw && top) nw.scrollTop = top;
        }
      });
    })();
    var esc = Site.esc, last = null, fetchedAt = 0, nextAt = 0, fails = 0, timer = null;
    var INTERVAL = {vote: 5000, active: 20000, quiet: 600000};   // vote in progress / floor active / nothing happening
    function clockSecs(x) {   /* timer.value holds the time left as "9:44" (or "1:02:03"); seconds_remaining is unreliable */
      var m = String(x == null ? "" : x).trim().match(/^(?:(\d+):)?(\d{1,2}):(\d{2})$/);
      return m ? (+(m[1] || 0)) * 3600 + (+m[2]) * 60 + (+m[3]) : NaN;
    }
    function left(v) {
      var tm = v && v.timer; if (!tm) return "";
      var sr = clockSecs(tm.value);
      if (!isFinite(sr)) { sr = Number(tm.seconds_remaining); if (!isFinite(sr) || sr <= 1) return ""; }
      var s = Math.max(0, Math.round(sr - (Date.now() - fetchedAt) / 1000));
      return s > 0 ? " \u00b7 " + Math.floor(s / 60) + ":" + ("0" + (s % 60)).slice(-2) + " left" : "";
    }
    var DEBUG = /[?&]live_debug=1/.test(location.search);
    var TL = [["next_votes", "Next votes"], ["first_votes", "First votes"], ["last_votes", "Last votes"], ["first_last_votes", "First and last votes"],
              ["morning_hour", "Morning hour"], ["legislative_business", "Legislative business"], ["last_votes_week", "Last votes of the week"]];
    /* The House counts as in session when the feed says so by a flag OR by what it reports the floor is doing now (now.value, for example
       "daily_business" or "voting"). The feed can omit the flags entirely during ordinary debate. Words that mean the House is out are not counted. */
    function isIn(f) {
      var fl = (f && f.flags) || {}, nv = String((f && f.now && f.now.value) || "").toLowerCase();
      if (fl.floor_activity || fl.voting || fl.live_video) return true;
      return !!nv && !/adjourn|recess|not.?in.?session|no.?session|out|closed|none|idle/.test(nv);
    }
    function plain(t) { return String(t || "").replace(/\*\*|__|`/g, "").replace(/\s+/g, " ").trim().slice(0, 300); }
    function clock(ts) { var d = new Date(ts); return isNaN(d) ? "" : d.toLocaleString(undefined, {weekday: "short", hour: "numeric", minute: "2-digit"}); }
    function strip(text, label) {   /* the feed repeats the label inside the text ("First votes: ..."); keep it once */
      var t = plain(text), re = new RegExp("^\\s*" + label.replace(/[.*+?^${}()|[\]\\]/g, "\\$&") + "\\s*(?:are|is|will be|:|-|–|—)?\\s*(?:expected\\s*)?(?:at|by|around)?\\s*", "i");
      return t.replace(re, "").replace(/^\s*(?:first\/last|first and last|next|last|first) votes\s*(?:are|is|will be|:)?\s*/i, "").replace(/^[:\-–—\s]+/, "");
    }
    function head(title, extra, on) {
      return '<div class="lh"><span class="dot' + (on === true ? " vote" : on === "on" ? " on" : " off") + '"></span><b>' + title + "</b>" + (extra || "") +
        '<span class="lnext" id="lnext"></span></div>';
    }
    /* ---- House Clerk floor actions: what the House is doing right now (debate on a bill, a motion, a recess ...) ---- */
    var CL = null, clAt = 0, clFail = 0, BT2 = {"house-bill": "HR", "senate-bill": "S", "house-resolution": "HRES", "senate-resolution": "SRES",
      "house-joint-resolution": "HJRES", "senate-joint-resolution": "SJRES", "house-concurrent-resolution": "HCONRES", "senate-concurrent-resolution": "SCONRES"};
    function billHref(u) {
      var m = /(\d+)(?:st|nd|rd|th)-congress\/([a-z-]+)\/(\d+)/.exec(String(u || ""));
      return m && BT2[m[2]] ? "bill.html?congress=" + m[1] + "&type=" + BT2[m[2]] + "&number=" + m[3] : "";
    }
    function parseClerk(xml) {
      var doc = new DOMParser().parseFromString(xml, "text/xml");
      if (doc.getElementsByTagName("parsererror").length) return null;
      var out = [];
      Array.prototype.forEach.call(doc.getElementsByTagName("floor_action"), function (fa) {
        var g = function (t) { var e = fa.getElementsByTagName(t)[0]; return e ? e.textContent.replace(/\s+/g, " ").trim() : ""; };
        var d = fa.getElementsByTagName("action_description")[0]; if (!d) return;
        var html = "", len = 0, cut = false;
        Array.prototype.forEach.call(d.childNodes, function (n) {
          if (cut) return;
          var txt = n.textContent.replace(/\s+/g, " ");
          if (!txt.trim() && n.nodeType === 3) { html += " "; return; }
          if (len + txt.length > 340) { txt = txt.slice(0, Math.max(0, 340 - len)).replace(/\s+\S*$/, "") + "\u2026"; cut = true; }
          len += txt.length;
          var href = n.nodeType === 1 && n.getAttribute("rel") === "bill" ? billHref(n.getAttribute("href")) : "";
          html += href ? '<a href="' + href + '">' + esc(txt) + "</a>" : esc(txt);
        });
        html = html.replace(/\s+([.,;:)])/g, "$1").replace(/\(\s+/g, "(").replace(/\s+/g, " ").trim();
        var tm = g("action_time").replace(/\s*-\s*$/, "").replace(/:\d\d(?=\s*[AP]\.M\.)/, "");
        out.push({time: tm, item: g("action_item"), html: html});
      });
      return out;   /* the Clerk lists the newest action first */
    }
    async function pollClerk() {
      if (!CLERK_URL || Date.now() - clAt < 55000 || Date.now() < clFail) return;
      clAt = Date.now();
      try {
        var r = await fetch(CLERK_URL + "?date=" + clerkDay());
        if (!r.ok) throw new Error(r.status);
        var list = parseClerk(await r.text());
        if (!list) throw new Error("xml");
        CL = list; clFail = 0; draw();
      } catch (e) { clFail = Date.now() + 300000; }   /* try again in 5 minutes; the banner works without it */
    }
    var CLOPEN = false;
    box.addEventListener("toggle", function (e) { if (e.target && e.target.id === "clfull") CLOPEN = e.target.open; }, true);
    function clerkHTML(n) {
      if (!CL || !CL.length) return "";
      var rows = CL.slice(0, n).map(function (a, i) { return '<div class="lx' + (i ? "" : " cur") + '"><b>' + esc(a.time) + " ET</b> \u2014 " + a.html + "</div>"; }).join("");
      return '<div class="lx more"><b>Now on the House floor</b> <span class="small">(House Clerk, latest action)</span>' + rows +
        (CL.length > n ? '<details id="clfull"' + (CLOPEN ? " open" : "") + '><summary>Full floor summary for today (' + CL.length + ' actions)</summary><div class="clall">' +
          CL.map(function (a) { return '<div class="lx"><b>' + esc(a.time) + " ET</b> \u2014 " + a.html + "</div>"; }).join("") + "</div></details>" : "") + "</div>";
    }
    function clerkNow() {   /* the bill the House is working on now: the newest of the last few actions that names one */
      if (!CL) return "";
      var a = CL.slice(0, 4).filter(function (x) { return x.item; })[0];
      return a ? a.item : "";
    }
    function clerkDay() { return new Date().toLocaleDateString("en-CA", {timeZone: "America/New_York"}).replace(/-/g, ""); }
    function floorPanel() {
      var f = last;
      if (!f) { box.style.display = "none"; return; }
      var fl = f.flags || {}, now = f.now || {}, tl = f.timeline || {}, rows = "";
      TL.forEach(function (p) {
        var x = tl[p[0]]; if (!x || !(x.text || x.timeStamp)) return;
        var body = strip(x.text, p[1]), when = x.timeStamp ? clock(x.timeStamp) : "";
        rows += "<div><b>" + p[1] + ":</b> " + (when ? "<b>" + esc(when) + "</b>" : "") + (when && body ? " — " : "") + esc(body) + "</div>";
      });
      var status = plain(now.text), inSession = isIn(f);
      box.className = inSession ? "live" : "live idle";   /* green while the House is in session, gray when it is not */
      var dbg = DEBUG ? '<pre class="small" style="white-space:pre-wrap">' + esc(JSON.stringify(f, null, 1).slice(0, 3000)) + "</pre>" : "";
      /* The feed has no flag that says the House is out, so "in session" is shown only when the feed reports floor activity;
         otherwise the box says what the feed says and makes no claim either way. */
      if (!status && !rows && !inSession && !fl.voting_day) {
        box.innerHTML = head("House floor", " · Not in session (no floor activity reported right now)", false) + dbg + attrib(); box.style.display = ""; return;
      }
      var cn = inSession ? clerkNow() : "";
      box.innerHTML = head("House floor", (inSession ? " · In session" : "") + (fl.voting_day ? " · Voting day" : ""), inSession ? "on" : false) +
        (status ? '<div class="lt">' + esc(status) + (cn ? " \u00b7 considering " + esc(cn) : "") + "</div>" : "") + (inSession ? clerkHTML(1) : "") + (rows ? '<div class="lp" style="display:block">' + rows + "</div>" : "") +
        (inSession ? '<div class="lp"><a href="' + esc(f.floor_video && /^https?:/.test(f.floor_video.url || "") ? f.floor_video.url : "https://live.house.gov") + '" target="_blank" rel="noopener">Watch the House floor live</a>' +
          "</div>" : "") +
        dbg + attrib();
      box.style.display = "";
    }
    function attrib() { return '<div class="lf">Floor information from <a href="https://domewatch.us/api" target="_blank" rel="noopener">DomeWatch</a>, a service of the House Democratic Whip’s office. Schedules can change.</div>'; }
    /* ---- link to the bill's page on this site, plus sponsor / cosponsors / latest action from the saved bill data ---- */
    var EX = {}, LATEST = null;
    Site.congresses().then(function (i) { LATEST = i && i.congresses && Math.max.apply(null, i.congresses.map(function (c) { return c.congress; })); }).catch(function () {});
    function billRef(b) {
      if (!b) return null;
      var m = /^([a-z]+)(\d+)-(\d+)$/i.exec(String(b.id || "")), ty, n, cg;
      if (m) { ty = m[1].toUpperCase(); n = +m[2]; cg = +m[3]; }
      else {
        m = /^([A-Z]+?)(\d+)$/.exec(String(b.number || "").replace(/[.\s]/g, "").toUpperCase());
        if (!m) return null;
        ty = m[1]; n = +m[2]; cg = LATEST;
        if (b.type) ty = String(b.type).toUpperCase();
      }
      if (!cg || !n || !/^(HR|S|HRES|SRES|HJRES|SJRES|HCONRES|SCONRES)$/.test(ty)) return null;
      return {ty: ty, n: n, cg: cg, key: cg + ty + n, href: "bill.html?congress=" + cg + "&type=" + ty + "&number=" + n};
    }
    async function loadExtra(ref) {
      EX[ref.key] = {html: ""};
      try {
        var meta = await Site.json("data/billlist/" + ref.cg + "/meta.json"), chunk = meta.chunk || 2000;
        var rows = await Site.json("data/billlist/" + ref.cg + "/" + ref.ty + "-" + Math.floor((ref.n - 1) / chunk) + ".json");
        var rec = rows.filter(function (r) { return r.n === ref.n; })[0] || null;
        var dir = await Site.json("data/members/directory.json").catch(function () { return []; });
        var det = await Site.chunkGet("data/billdetail/" + ref.cg, ref.ty, ref.n), parts = [];
        if (rec && rec.s) {
          var e = dir.filter(function (x) { return x.id === rec.s; })[0];
          if (e) { var c = (e.c && e.c[ref.cg]) || {};
            parts.push('<b>Sponsor:</b> <a href="' + Site.memberHref(rec.s, ref.cg) + '">' + esc(e.first + " " + e.last) + "</a> (" + esc((c.party || rec.sp || "") + (c.state ? "-" + c.state : "") + (c.district ? "-" + c.district : "")) + ")"); }
        }
        if (rec && rec.d) parts.push("<b>Introduced:</b> " + esc(Site.fmtDate(rec.d)));
        if (rec) {
          var tot = (rec.cd || 0) + (rec.cr || 0) + (rec.ci || 0);
          parts.push("<b>Cosponsors:</b> " + tot + (tot ? " (" + [rec.cd ? rec.cd + " D" : "", rec.cr ? rec.cr + " R" : "", rec.ci ? rec.ci + " other" : ""].filter(Boolean).join(", ") + (rec.cd && rec.cr ? ", bipartisan" : "") + ")" : ""));
        }
        var html = parts.length ? '<div class="lx">' + parts.join(" \u00b7 ") + "</div>" : "";
        var acts = (det && det.a) || [];
        if (acts.length) {
          var la = acts.slice().sort(function (a, b) { return String(a.d || "") < String(b.d || "") ? -1 : 1; })[acts.length - 1];
          html += '<div class="lx"><b>Latest action' + (la.d ? " (" + esc(Site.fmtDate(la.d)) + ")" : "") + ":</b> " + esc(Site.clip(la.t || "", 260)) + "</div>";
        }
        EX[ref.key] = {html: html};
        draw();
      } catch (e) { /* the bill is not in the saved data yet: the banner still links to its page */ }
    }
    function num(x) { x = Number(x); return isFinite(x) ? x : 0; }
    function pc(c) { c = c || {}; return {y: num(c.yeas), n: num(c.nays), p: num(c.present), nv: num(c.not_voting)}; }
    function partyRow(label, c, color, mx) {
      /* the bar is as long as the party is large (the biggest party fills the track); yes on the left, no on the right, gray in the middle for everyone who has not voted */
      var tot = c.y + c.n + c.p + c.nv || 1, w = (tot / (mx || tot)) * 100, gray = c.p + c.nv;
      return '<div class="lpr"><span class="lpn">' + label + '</span><div class="lpw"><div class="lpb" style="width:' + w.toFixed(1) + '%" title="' + tot + ' members">' +
        (c.y ? '<i style="width:' + c.y / tot * 100 + '%;background:' + color + '" title="Yes"></i>' : "") +
        (gray ? '<i style="width:' + gray / tot * 100 + '%;background:#d0d5dd" title="Present / not voting"></i>' : "") +
        (c.n ? '<i style="width:' + c.n / tot * 100 + '%;background:' + color + ';opacity:.4" title="No"></i>' : "") + '</div></div><span class="lpt">' +
        c.y + " yes · " + c.n + " no" + (c.p ? " · " + c.p + " present" : "") + (c.nv ? " · " + c.nv + " not voting" : "") + " · " + tot + " members</span></div>";
    }
    function draw() {
      var f = last, v = f && f.votes;
      if (!v || !v.counts) { floorPanel(); return; }
      var open = v.status === "open" || (f.now && f.now.value === "voting");
      var stamp = v.updatedAt || (v.timer && v.timer.timestamp), age = stamp ? (Date.now() - new Date(stamp).getTime()) / 60000 : 999;
      if (!open && !(age < 20)) { floorPanel(); return; }
      var rc = v.roll_call || {}, b = rc.bill || {}, t = pc(v.counts.totals);
      var D = pc(v.counts.blue), R = pc(v.counts.red), O = pc(v.counts.white);
      var members = t.y + t.n + t.p + t.nv;   /* every member on the roll, voted or not */
      var c = {yes: t.y, no: t.n, dY: D.y, dN: D.n, rY: R.y, rN: R.n, iY: O.y, iN: O.n, nv: t.p + t.nv,
               mY: false, mN: false};
      /* Check / X appear once the result cannot change whatever the members who have not voted do.
         Simple majority: more than half of all members voted yes (check) or no (X).
         Two-thirds votes (suspend the rules, veto override, constitutional amendments): yes from 2/3 of all members passes it, no from more than 1/3 of all members blocks it.
         A finished two-thirds vote is judged on the Yeas and Nays cast, as the House does. */
      var two = /suspend(?:ing)? the rules|veto|two[- ]thirds|2\/3|constitutional amendment/i.test([rc.description, rc.question, rc.type, rc.name].join(" "));
      if (two) {
        var base = open ? members : t.y + t.n;
        c.mY = t.y * 3 >= 2 * base && t.y > 0; c.mN = t.n * 3 > base;
        if (c.mY && c.mN) c.mY = false;
      } else { c.mY = t.y * 2 > members; c.mN = t.n * 2 > members; }
      c.two = two;
      var pt = function (x) { return x.y + x.n + x.p + x.nv; }, mx = Math.max(pt(D), pt(R), pt(O));
      box.className = open ? "live open" : "live";
      var ref = billRef(b), ex = "";
      if (ref) { if (!EX[ref.key]) loadExtra(ref); ex = (EX[ref.key] || {}).html || ""; }
      var tl = f.timeline || {}, fl = f.flags || {}, more = "", nowt = plain((f.now || {}).text);
      TL.forEach(function (p) { var x = tl[p[0]]; if (x && (x.text || x.timeStamp) && (p[0] === "next_votes" || p[0] === "last_votes" || p[0] === "first_votes")) {
        var body = strip(x.text, p[1]), when = x.timeStamp ? clock(x.timeStamp) : "";
        more += "<div><b>" + p[1] + ":</b> " + (when ? "<b>" + esc(when) + "</b>" : "") + (when && body ? " \u2014 " : "") + esc(body) + "</div>"; } });
      if (fl.live_video && f.floor_video && /^https?:/.test(f.floor_video.url || "")) more += '<div><a href="' + esc(f.floor_video.url) + '" target="_blank" rel="noopener">Watch the House floor live</a></div>';
      box.innerHTML = head(open ? "House vote in progress" : "House vote just closed", (rc.number ? " · Roll call " + esc(rc.number) : "") + (two ? " · Needs a two-thirds majority" : "") + (open ? esc(left(v)) : ""), open ? true : "on") +
        '<div class="lt">' + (ref ? '<a href="' + ref.href + '" title="Open this bill on Open Congress">' : "") + esc([b.number, b.title].filter(Boolean).join(" \u2014 ") || rc.description || "") + (ref ? "</a>" : "") + (rc.description && b.number ? " \u00b7 " + esc(rc.description) : "") +
        (rc.question && rc.question !== rc.description ? " \u00b7 " + esc(rc.question) : "") + "</div>" + ex +
        (nowt && nowt !== "string" ? '<div class="lx"><b>On the floor:</b> ' + esc(nowt) + "</div>" : "") +
        '<div class="lchart">' + Site.tallyHTML(c) + "</div>" +
        '<div class="ln small">' + (t.p ? t.p + " present \u00b7 " : "") + t.nv + " not voting</div>" +
        (more ? '<div class="lx more">' + more + "</div>" : "") + clerkHTML(1) + '<div class="lparty">' + partyRow("Democratic", D, Site.HEX.dY, mx) + partyRow("Republican", R, Site.HEX.rY, mx) +
        (pt(O) ? partyRow("Other", O, Site.HEX.iY, mx) : "") + "</div>" +
        (DEBUG ? '<pre class="small" style="white-space:pre-wrap">' + esc(JSON.stringify({timer: v.timer, status: v.status, updatedAt: v.updatedAt, totals: v.counts.totals}, null, 1)) + "</pre>" : "") +
        '<div class="lf">Preliminary live tally from <a href="https://domewatch.us/api" target="_blank" rel="noopener">DomeWatch</a>, a service of the House Democratic Whip’s office. The official roll call is posted by the Clerk and appears in the list below after the next update.</div>';
      box.style.display = "";
    }
    function tickNext() {
      var el = document.getElementById("lnext"); if (!el) return;
      var s = Math.max(0, Math.round((nextAt - Date.now()) / 1000));
      el.textContent = "next update in " + (s >= 120 ? Math.ceil(s / 60) + " min" : s + " s");
    }
    async function poll() {
      var wait = INTERVAL.active;
      try {
        var r = await fetch(LIVE_URL, {headers: {Accept: "application/json"}});
        if (r.status === 429) { wait = Math.max(60000, (+r.headers.get("Retry-After") || 60) * 1000); }
        else {
          if (!r.ok) throw new Error(r.status);
          last = await r.json(); fails = 0; fetchedAt = Date.now();
          var open = last.votes && (last.votes.status === "open" || (last.now && last.now.value === "voting"));
          var fl = last.flags || {}, active = open || isIn(last) || fl.voting_day;
          wait = open ? INTERVAL.vote : active ? INTERVAL.active : INTERVAL.quiet;
          draw();
          if (isIn(last) || open) pollClerk();
        }
      } catch (e) { fails++; wait = Math.min(300000, 30000 * fails); if (fails >= 3) { box.style.display = "none"; wait = 600000; } }
      nextAt = Date.now() + wait;
      timer = setTimeout(loop, wait);
    }
    function loop() { if (document.hidden) { nextAt = Date.now() + 5000; timer = setTimeout(loop, 5000); return; } poll(); }
    setInterval(function () { if (last && isIn(last) && !document.hidden) pollClerk(); if (box.style.display !== "none") { if (last && last.votes && last.votes.timer) draw(); tickNext(); } }, 1000);
    loop();
  };

  /* "Follow with RSS" row; feeds exist only for the newest Congress. after = element to insert behind, links = [[label, path], ...] */
  Site.rss = async function (after, cg, links) {
    if (!after || !links.length) return;
    var info = await Site.congresses(), cur = info && info.congresses && Math.max.apply(null, info.congresses.map(function (c) { return c.congress; }));
    if (cg != null && cur && +cg !== cur) return;
    var p = document.createElement("p"); p.className = "small rss";
    p.innerHTML = '<b>Follow with RSS:</b> ' + links.map(function (l) { return '<a href="' + l[1] + '">' + Site.esc(l[0]) + "</a>"; }).join(" · ") + ' <a href="data.html#feeds" title="What is RSS?">(what is this?)</a>';
    after.parentNode.insertBefore(p, after.nextSibling);
  };

  /* ---------- footer on every page ---------- */
  Site.REPO = "https://github.com/aaronneallucas/OpenCongress";
  Site.footer = function () {
    if (document.getElementById("sitefoot")) return;
    var f = document.createElement("footer");
    f.id = "sitefoot"; f.className = "sitefoot";
    f.innerHTML = '<div><a href="about.html">About</a> · <a href="' + Site.REPO + '" target="_blank" rel="noopener">Source code on GitHub</a> · ' +
      '<a href="' + Site.REPO + '/archive/refs/heads/main.zip" rel="noopener">Download everything (ZIP)</a> · <a href="data.html">Data</a> · <a href="data.html#feeds">RSS feeds</a></div>' +
      '<div>Data sources: <a href="https://www.congress.gov" target="_blank" rel="noopener">Congress.gov</a> · ' +
      '<a href="https://www.senate.gov" target="_blank" rel="noopener">Senate.gov</a> · ' +
      '<a href="https://clerk.house.gov" target="_blank" rel="noopener">House Clerk</a> · ' +
      '<a href="https://domewatch.us/api" target="_blank" rel="noopener">DomeWatch</a> (live votes)</div>' +
      '<div id="lastup">Last updated: checking…</div>';
    document.body.appendChild(f);
    var al = document.createElement("link"); al.rel = "alternate"; al.type = "application/rss+xml"; al.title = "Open Congress: latest roll call votes"; al.href = "data/feeds/votes.xml"; document.head.appendChild(al);
    Site.json("data/status.json").then(function (st) {
      var d = new Date(st.updated);
      document.getElementById("lastup").textContent = "Data last updated: " + (isNaN(d) ? st.updated : d.toLocaleString([], {dateStyle: "medium", timeStyle: "short"}));
    }).catch(function () { document.getElementById("lastup").textContent = ""; });
  };

  Site.nav = async function (active) {
    if (active === "home" || active === "votes") setTimeout(Site.live, 0);
    var host = document.getElementById("nav");
    if (!host) return;
    Site.footer();
    var c = await Site.congresses();
    var list = c ? c.congresses : [{congress: 119, years: "2025–2027", chambers: ["house", "senate"]}];
    var latest = c ? c.latest : 119;
    function link(page, ch, cg, text) {
      return '<a href="' + page + '?chamber=' + ch + '&congress=' + cg + '">' + text + "</a>";
    }
    function menu(page, label) {
      var cur = list.filter(function (x) { return x.congress === latest; })[0] || list[0];
      var h = '<div class="menu"><div class="mh">' + Site.ordinal(cur.congress) + " Congress (current)</div>";
      cur.chambers.forEach(function (ch) { h += link(page, ch, cur.congress, Site.chamberName(ch) + " " + label); });
      var prev = list.filter(function (x) { return x.congress !== cur.congress; });
      if (prev.length) {
        h += '<div class="mh">Previous Congresses</div>';
        prev.forEach(function (x) {
          h += '<div class="mrow"><span>' + Site.ordinal(x.congress) + " (" + x.years + ")</span>" +
            x.chambers.map(function (ch) { return link(page, ch, x.congress, Site.chamberName(ch)); }).join("") + "</div>";
        });
      }
      return h + "</div>";
    }
    function tab(name, text, page, label) {
      return '<div class="tab dd' + (active === name ? " on" : "") + '"><button type="button" aria-haspopup="true" aria-expanded="false">' +
        text + " ▾</button>" + menu(page, label) + "</div>";
    }
    host.innerHTML = '<nav class="topnav"><a class="brand" href="index.html">Open Congress</a>' +
      tab("votes", "Votes", "votes.html", "votes") + tab("members", "Members", "members.html", "members") +
      '<div class="tab' + (active === "bills" ? " on" : "") + '"><button type="button" data-href="bills.html">Bills</button></div>' +
      '<div class="tab' + (active === "committees" ? " on" : "") + '"><button type="button" data-href="committees.html">Committees</button></div>' +
      '<div class="tab' + (active === "nominations" ? " on" : "") + '"><button type="button" data-href="nominations.html">Nominations</button></div>' +
      '<div class="tab' + (active === "hearings" ? " on" : "") + '"><button type="button" data-href="hearings.html">Hearings</button></div>' +
      '<div class="tab' + (active === "relationships" ? " on" : "") + '"><button type="button" data-href="relationships.html">Relationships</button></div>' +
      '<div class="tab' + (active === "compare" ? " on" : "") + '"><button type="button" data-href="compare.html">Compare</button></div>' +
      '<div class="tab' + (active === "data" ? " on" : "") + '"><button type="button" data-href="data.html">Data</button></div>' +
      '<div class="tab' + (active === "you" ? " on" : "") + '"><button type="button" data-href="you.html">Rep. You</button></div>' +
      '<div class="tab' + (active === "projects" ? " on" : "") + '"><button type="button" data-href="projects.html">Projects</button></div></nav>';
    host.querySelectorAll("[data-href]").forEach(function (b) { b.addEventListener("click", function () { location.href = b.dataset.href; }); });
    var tabs = host.querySelectorAll(".dd");
    function closeAll() {
      tabs.forEach(function (t) { t.classList.remove("open"); t.firstChild.setAttribute("aria-expanded", "false"); });
    }
    tabs.forEach(function (t) {
      t.firstChild.addEventListener("click", function (e) {
        e.stopPropagation();
        var was = t.classList.contains("open");
        closeAll();
        if (!was) { t.classList.add("open"); t.firstChild.setAttribute("aria-expanded", "true"); }
      });
    });
    document.addEventListener("click", closeAll);
    document.addEventListener("keydown", function (e) { if (e.key === "Escape") closeAll(); });
  };


  /* ---------- shared helpers: bill labels, tally bar, rankings, Maverick score ---------- */
  var BL = {HR: "H.R.", S: "S.", HJRES: "H.J.Res.", SJRES: "S.J.Res.", HCONRES: "H.Con.Res.", SCONRES: "S.Con.Res.", HRES: "H.Res.", SRES: "S.Res.", PN: "PN"};
  Site.billLabel = function (b) {
    var m = String(b || "").match(/^([A-Za-z]+)\s*(\d+(?:-\d+)?)$/);
    if (!m || !BL[m[1].toUpperCase()]) return String(b || "");
    return BL[m[1].toUpperCase()] + " " + m[2];
  };

  /* Bill titles and amendment purposes saved by the update script (data/bills/{cg}.json). */
  var BILLS = {};
  Site.bills = function (cg) {
    if (!BILLS[cg]) BILLS[cg] = Site.json("data/bills/" + cg + ".json").catch(function () { return {bills: {}, amendments: {}}; });
    return BILLS[cg];
  };
  /* One line of context for a vote: the bill's title, or for an amendment its purpose. */
  Site.context = function (v, T) {
    T = T || {};
    var am = v.amendment && T.amendments && T.amendments[v.amendment], b = v.bill && T.bills && T.bills[v.bill];
    if (v.amendment) {
      var to = v.bill ? Site.billLabel(v.bill) : (am && am.to ? Site.billLabel(am.to) : "");
      var what = am && am.p ? am.p : (b && b.t) || (am && am.tt) || "";
      return "Amendment" + (to ? " to " + to : "") + (what ? ": " + what : "");
    }
    return (b && b.t) || "";
  };
  /* Page numbers plus "Show more". o = {total, size, lo, hi, sizes, onPage(n), onMore(), onSize(n)}; lo..hi is the range of pages on screen. */
  Site.pager = function (els, o) {
    var pages = Math.max(1, Math.ceil(o.total / o.size)), seen = {}, nums = [];
    function add(p) { if (p >= 1 && p <= pages && !seen[p]) { seen[p] = 1; nums.push(p); } }
    add(1); for (var p = o.lo - 2; p <= o.hi + 2; p++) add(p); add(pages);
    nums.sort(function (a, b) { return a - b; });
    var from = o.total ? (o.lo - 1) * o.size + 1 : 0, to = Math.min(o.total, o.hi * o.size);
    var h = '<span class="pi">' + (o.total ? "Showing " + from.toLocaleString() + "\u2013" + to.toLocaleString() + " of " + o.total.toLocaleString() : "Nothing to show") + "</span>";
    if (pages > 1) {
      h += '<span class="pn"><button data-p="' + (o.lo - 1) + '"' + (o.lo <= 1 ? " disabled" : "") + ">\u2039 Prev</button>";
      var prev = 0;
      nums.forEach(function (p) {
        if (p - prev > 1) h += '<span class="pe">\u2026</span>';
        h += '<button data-p="' + p + '"' + (p >= o.lo && p <= o.hi ? ' class="on"' : "") + ">" + p + "</button>";
        prev = p;
      });
      h += '<button data-p="' + (o.hi + 1) + '"' + (o.hi >= pages ? " disabled" : "") + ">Next \u203a</button></span>";
    }
    if (o.total > Math.min.apply(null, o.sizes || [25, 50, 100]))
      h += '<label class="ps">Per page <select data-s>' + (o.sizes || [25, 50, 100]).map(function (n) { return '<option value="' + n + '"' + (n === o.size ? " selected" : "") + ">" + n + "</option>"; }).join("") + "</select></label>";
    if (o.hi < pages) h += '<button class="pm" data-more="1">Show more</button>';
    els.forEach(function (el) {
      if (!el) return;
      el.className = "pager";
      el.style.display = o.total ? "" : "none";
      el.innerHTML = h;
      el.querySelectorAll("button[data-p]").forEach(function (b) { b.onclick = function () { o.onPage(parseInt(b.getAttribute("data-p"), 10)); }; });
      var m = el.querySelector("[data-more]"); if (m) m.onclick = function () { o.onMore(); };
      var sel = el.querySelector("select[data-s]"); if (sel) sel.onchange = function () { o.onSize(parseInt(this.value, 10)); };
    });
  };
  /* ---------- presidential nominations ---------- */
  Site.NOM_CATS = [["judicial", "Judges"], ["ambassador", "Ambassadors and diplomats"], ["law", "U.S. Attorneys and Marshals"],
    ["dept", "Department leadership"], ["agency", "Boards, commissions and agencies"], ["other", "Other civilian"]];
  Site.nomCat = function (r) {
    if (r.m) return "military";
    var t = (r.d || "") + " " + (r.o || "");
    if (/\bJudge\b|Court of (Appeals|International Trade|Federal Claims|Veterans)|Circuit|Tax Court/i.test(t)) return "judicial";
    if (/Ambassador|Chief of Mission|Consul/i.test(t)) return "ambassador";
    if (/United States Attorney|United States Marshal|Marshal for the/i.test(t)) return "law";
    if (/Secretary of|Under Secretary|Assistant Secretary|Deputy Secretary|General Counsel|Inspector General|Chief Financial Officer|Solicitor/i.test(t)) return "dept";
    if (/Commission|Board|Corporation|Authority|Federal Reserve|Council|Foundation|Institute|Administrator|Director|Postal|Agency|Service/i.test(t)) return "agency";
    return "other";
  };
  /* outcome from the text of the latest action: {k: confirmed|withdrawn|returned|rejected|acted|pending, date, yea, nay, roll, voice} */
  Site.nomStatus = function (r) {
    var t = r.t || "", o = {k: "pending", date: r.a || ""};
    if (/^Confirmed by the Senate/i.test(t)) {
      o.k = "confirmed";
      var v = t.match(/(\d+)\s*-\s*(\d+)/), rv = t.match(/Record Vote Number:\s*(\d+)/);
      if (v) { o.yea = +v[1]; o.nay = +v[2]; }
      if (rv) o.roll = +rv[1];
      o.voice = /voice vote|unanimous consent/i.test(t);
    } else if (/^Withdrawn/i.test(t)) o.k = "withdrawn";
    else if (/^Returned to the President/i.test(t)) o.k = "returned";
    else if (/^(Rejected|Failed)/i.test(t)) o.k = "rejected";
    else if (/^Message on Senate action/i.test(t)) o.k = "acted";
    return o;
  };
  Site.NOM_STATUS = {confirmed: ["Confirmed", "y"], withdrawn: ["Withdrawn", "g"], returned: ["Returned to the President", "g"],
    rejected: ["Rejected", "n"], acted: ["Senate acted (outcome not in latest action)", "g"], pending: ["Pending", "p"]};
  Site.nomUrl = function (cg, n) { return "https://www.congress.gov/nomination/" + Site.ordinal(cg).toLowerCase() + "-congress/" + n; };
  Site.eventUrl = function (cg, ch, id) { return "https://www.congress.gov/event/" + Site.ordinal(cg).toLowerCase() + "-congress/" + ch + "-event/" + id; };
  /* small download helpers (CSV opens cleanly in Excel; cells that start with = + - @ are neutralized) */
  function csvCell(v) { v = String(v == null ? "" : v); if (/^[=+\-@]/.test(v)) v = "'" + v; return /[",\n]/.test(v) ? '"' + v.replace(/"/g, '""') + '"' : v; }
  Site.csv = function (head, rows) { return "\ufeff" + [head].concat(rows).map(function (r) { return r.map(csvCell).join(","); }).join("\r\n") + "\r\n"; };
  Site.saveFile = function (name, text, type) {
    var a = document.createElement("a");
    a.href = URL.createObjectURL(new Blob([text], {type: (type || "text/csv") + ";charset=utf-8"}));
    a.download = name; document.body.appendChild(a); a.click();
    setTimeout(function () { URL.revokeObjectURL(a.href); a.remove(); }, 500);
  };
  /* one bill's entry from a 250-bill chunk file such as data/billdetail/119/HR-0.json; null when absent */
  Site.chunkGet = async function (dir, ty, n) {
    try { var j = await Site.json(dir + "/" + String(ty).toUpperCase() + "-" + Math.floor((n - 1) / 250) + ".json"); return j[String(n)] || null; }
    catch (e) { return null; }
  };
  /* "PN123" or "PN12-1" -> {n, p} */
  Site.pnParts = function (s) { var m = String(s || "").toUpperCase().replace(/\s+/g, "").match(/^PN(\d+)(?:-(\d+))?$/); return m ? {n: m[1], p: m[2] || ""} : null; };
  Site.nomHref = function (cg, n, p) { return "nomination.html?congress=" + cg + "&n=" + n + (p ? "&p=" + p : ""); };
  Site.hearingHref = function (cg, id) { return "hearing.html?congress=" + cg + "&id=" + id; };
  Site.committeeHref = function (cg, code) { return "committee.html?congress=" + cg + "&code=" + code; };
  /* one row of the bill list (title, sponsor, dates); loads only the 2000-bill chunk it lives in */
  var BLC = {};
  Site.billRow = async function (cg, ty, n) {
    ty = String(ty).toUpperCase(); n = +n;
    var k = cg + "|" + ty + "|" + Math.floor((n - 1) / 2000);
    if (!BLC[k]) BLC[k] = Site.json("data/billlist/" + cg + "/" + ty + "-" + Math.floor((n - 1) / 2000) + ".json").catch(function () { return []; });
    var rows = await BLC[k];
    for (var i = 0; i < rows.length; i++) if (rows[i].n === n) return rows[i];
    return null;
  };
  Site.clip = function (s, n) { s = String(s || ""); return s.length > n ? s.slice(0, n - 1).replace(/\s+\S*$/, "") + "\u2026" : s; };
  /* Major votes: data/major-votes.json maps "chamber-congress-session-roll" to {"title": "..."}. Marked votes get a star, a yellow background and the custom title. */
  Site.loadMajors = async function () {
    if (Site._mj) return Site._mj;
    var j = {};
    try { j = await Site.json("data/major-votes.json"); } catch (e) {}
    Site._mj = j && typeof j === "object" ? j : {};
    return Site._mj;
  };
  Site.majorKey = function (ch, cg, session, roll) { return [ch, cg, session, roll].join("-"); };
  Site.major = function (ch, cg, v) {
    var m = (Site._mj || {})[Site.majorKey(ch, cg || v.congress, v.session, v.roll)];
    return m ? (typeof m === "string" ? {title: m} : m) : null;
  };
  Site.majorLine = function (m) {   /* star + custom title, for vote lists */
    return '<div class="mtitle"><span class="star" aria-hidden="true">\u2605</span> <span class="mlabel">Major vote:</span> ' + Site.esc(m.title || "Untitled") + "</div>";
  };
  Site.voteTitle = function (j) {
    return "Roll Call " + j.roll + (j.bill ? " \u2014 " + Site.billLabel(j.bill) : (j.question ? " \u2014 " + j.question : ""));
  };
  Site.tallyHTML = function (c, noPills) {
    var N = function (x) { x = Number(x); return isFinite(x) ? x : 0; };
    var yes = c.yes != null ? N(c.yes) : N(c.dY) + N(c.rY) + N(c.iY);
    var no = c.no != null ? N(c.no) : N(c.dN) + N(c.rN) + N(c.iN);
    var tot = yes + no, segs;
    if ("dY" in c) segs = ["dY", "rY", "iY", "dN", "rN", "iN"].map(function (k) { return [N(c[k]), Site.HEX[k]]; });
    else segs = [[yes, "#1e8e4e"], [no, "#c62828"]];
    var yp = tot ? (100 * yes / tot).toFixed(1) : "0.0", np = tot ? (100 - parseFloat(yp)).toFixed(1) : "0.0";
    var nv = N(c.nv), all = tot + nv;   /* live box: members who have not voted fill the middle of the bar in gray */
    var h = '<div class="tw">' + (noPills ? "" : '<div class="pills"><span class="pill y">YES ' + yes + "</span>" + (c.mY ? '<span class="tk" title="A majority of all members voted yes">&#10003;</span>' : "") + '<span class="pill n">NO ' + no + "</span>" + (c.mN ? '<span class="tx" title="A majority of all members voted no">&#10007;</span>' : "") + "</div>");
    if (tot) {
      h += '<div class="brk">' +
        (yes ? '<div style="flex:' + yes + '"><span class="cy">' + yp + "%</span></div>" : "") +
        (nv ? '<div class="gap" style="flex:' + nv + '"></div>' : "") +
        (no ? '<div style="flex:' + no + '"><span class="cn">' + np + "%</span></div>" : "") + "</div>";
    }
    var bar = segs.map(function (s) { return [s[0], s[1]]; });
    if (nv && "dY" in c) bar.splice(3, 0, [nv, "#d0d5dd"]);
    else if (nv) bar.splice(1, 0, [nv, "#d0d5dd"]);
    h += '<div class="tbar">' + bar.map(function (s) {
      return s[0] ? '<i style="width:' + (s[0] / (all || 1) * 100) + '%;background:' + s[1] + '"></i>' : "";
    }).join("") + "</div></div>";
    return h;
  };
  /* Represent-style tally table: Yes / No / Present / Not voting by party, with a check or X by the deciding total. */
  Site.partyTable = function (c, passed) {
    var rows = [["Democratic", "d"], ["Republican", "r"]];
    if ((c.iY || 0) + (c.iN || 0) + (c.iP || 0) + (c.iNV || 0)) rows.push(["Independent", "i"]);
    var tot = {Y: 0, N: 0, P: 0, NV: 0};
    var mark = function (k) { return passed === true && k === "Y" ? ' <span class="ck">&#10003;</span>' : passed === false && k === "N" ? ' <span class="xx">&#10007;</span>' : ""; };
    var h = '<table class="pt"><thead><tr><th></th><th>Yes</th><th>No</th><th>Present</th><th>Not voting</th></tr></thead><tbody>';
    rows.forEach(function (r) {
      var v = {Y: c[r[1] + "Y"] || 0, N: c[r[1] + "N"] || 0, P: c[r[1] + "P"] || 0, NV: c[r[1] + "NV"] || 0};
      Object.keys(v).forEach(function (k) { tot[k] += v[k]; });
      h += "<tr><th>" + r[0] + "</th><td>" + v.Y + "</td><td>" + v.N + "</td><td>" + v.P + "</td><td>" + v.NV + "</td></tr>";
    });
    h += '<tr class="tt"><th>Total</th>' + ["Y", "N", "P", "NV"].map(function (k) { return "<td>" + tot[k] + mark(k) + "</td>"; }).join("") + "</tr></tbody></table>";
    return h;
  };
  /* Maverick points for one vote: party members with the majority minus party members against.
     v = index entry (dY,dN,rY,rN); party = "D"/"R"; code = matrix character (uppercase = against party). */
  Site.mavPoints = function (v, party, code) {
    if (code !== "Y" && code !== "N") return 0;
    var a = party === "D" ? v.dY : party === "R" ? v.rY : null, b = party === "D" ? v.dN : party === "R" ? v.rN : null;
    if (a == null || b == null) return 0;
    return Math.abs(a - b);
  };
  /* Rankings among one chamber and Congress. Rank 1 = most missed / most against party / highest Maverick score.
     Ties share a rank. Missed and against-party use percentages and need at least 25% of the chamber's maximum
     number of votes, so members who served only briefly are not ranked. */
  Site.ranks = function (dir, ch, cg) {
    var list = dir.filter(function (e) { var s = e.c && e.c[cg]; return s && s.chamber === ch && s.eligible > 0; });
    var maxE = 0, maxP = 0;
    list.forEach(function (e) { var s = e.c[cg]; maxE = Math.max(maxE, s.eligible); maxP = Math.max(maxP, s.partyVotes || 0); });
    function rank(items, val) {
      items.sort(function (a, b) { return val(b) - val(a); });
      var out = {}, r = 0;
      items.forEach(function (e, i) { if (i === 0 || val(e) !== val(items[i - 1])) r = i + 1; out[e.id] = r; });
      return {map: out, n: items.length};
    }
    var m = rank(list.filter(function (e) { return e.c[cg].eligible >= 0.25 * maxE; }), function (e) { return e.c[cg].missed / e.c[cg].eligible; });
    var a = rank(list.filter(function (e) { var s = e.c[cg]; return s.partyVotes > 0 && s.partyVotes >= 0.25 * maxP; }), function (e) { var s = e.c[cg]; return s.against / s.partyVotes; });
    var v = rank(list.filter(function (e) { return e.c[cg].partyVotes > 0; }), function (e) { return e.c[cg].maverick || 0; });
    return {missed: m, against: a, maverick: v};
  };
  Site.rankText = function (R, kind, id) {
    var r = R[kind].map[id];
    return r ? "#" + r + " of " + R[kind].n : "\u2014";
  };


  /* ---------- roll call counts by Congress: cumulative lines by day since the Congress began ---------- */
  Site.COLORS = ["#1d1d1b", "#2f6fb5", "#c0504d", "#5a9a3a", "#8e5ba6", "#d98c1f", "#2a9d9d", "#8a8a8a"];
  Site.congressStart = function (cg) { return Date.UTC(1789 + 2 * (cg - 1), 0, 3); };
  Site.cumulative = function (index, cg) {
    var start = Site.congressStart(cg), days = [];
    index.forEach(function (v) {
      var t = Date.parse(String(v.date || "").slice(0, 10));
      if (!isNaN(t)) days.push(Math.max(0, Math.round((t - start) / 86400000)));
    });
    days.sort(function (a, b) { return a - b; });
    var pts = [[0, 0]];
    days.forEach(function (d, i) { pts.push([d, i + 1]); });
    return {pts: pts, total: days.length, last: days.length ? days[days.length - 1] : 0};
  };
  /* the same, from a {date: count} map */
  Site.cumulativeCounts = function (map, cg) {
    var start = Site.congressStart(cg), pts = [[0, 0]], tot = 0, last = 0;
    Object.keys(map || {}).sort().forEach(function (k) {
      var t = Date.parse(k);
      if (isNaN(t)) return;
      var d = Math.max(0, Math.round((t - start) / 86400000));
      tot += map[k]; last = d; pts.push([d, tot]);
    });
    return {pts: pts, total: tot, last: last};
  };
  Site.countAt = function (c, day) {
    var n = 0;
    c.pts.forEach(function (p) { if (p[0] <= day) n = p[1]; });
    return n;
  };
  /* series: [{label, color, bold, c:cumulative}] ; draws into el (SVG) and wires a hover readout */
  Site.lineChart = function (el, series, opt) {
    opt = opt || {};
    var W = opt.w || 460, H = opt.h || 260, L = 44, R = 14, T = 12, B = 34, FROM = opt.from || 0, DAYS = opt.from != null ? Math.max(7, opt.to - opt.from) : 731;
    var ymax = 10;
    series.forEach(function (s) { ymax = Math.max(ymax, s.c.total); });
    var step = ymax <= 50 ? 10 : ymax <= 150 ? 25 : ymax <= 300 ? 50 : ymax <= 700 ? 100 : 200;
    ymax = Math.ceil(ymax / step) * step;
    function X(d) { return L + (d - FROM) / DAYS * (W - L - R); }
    function Y(v) { return T + (1 - v / ymax) * (H - T - B); }
    var g = "";
    for (var v = 0; v <= ymax; v += step)
      g += '<line x1="' + L + '" x2="' + (W - R) + '" y1="' + Y(v) + '" y2="' + Y(v) + '" stroke="#e6e6e0"/><text x="' + (L - 6) + '" y="' + (Y(v) + 4) + '" font-size="11" fill="#6b6b66" text-anchor="end">' + v + "</text>";
    var TICKS = [[0, "Jan 3"], [182, "Jul"], [365, "Jan, yr 2"], [547, "Jul"], [730, "Jan 3"]];
    if (opt.from != null) {   /* a range that starts when the bill was introduced: label five evenly spaced dates */
      var c0 = Site.congressStart(opt.cg);
      TICKS = [0, 1, 2, 3, 4].map(function (k) {
        var dd = Math.round(FROM + DAYS * k / 4);
        return [dd, new Date(c0 + dd * 86400000).toLocaleDateString(undefined, {month: "short", day: "numeric", timeZone: "UTC"})];
      });
    }
    TICKS.forEach(function (t) {
      g += '<text x="' + X(t[0]) + '" y="' + (H - 12) + '" font-size="11" fill="#6b6b66" text-anchor="' + (t === TICKS[0] ? "start" : t === TICKS[TICKS.length - 1] ? "end" : "middle") + '">' + t[1] + "</text>";
    });
    series.slice().reverse().forEach(function (s) {
      var d = "", prev = 0;
      s.c.pts.forEach(function (p, i) {
        d += (i ? "L" : "M") + X(p[0]).toFixed(1) + " " + Y(prev).toFixed(1) + (i ? "L" + X(p[0]).toFixed(1) + " " + Y(p[1]).toFixed(1) : "");
        prev = p[1];
      });
      d += "L" + X(s.c.last).toFixed(1) + " " + Y(s.c.total).toFixed(1);
      g += '<path d="' + d + '" fill="none" stroke="' + s.color + '" stroke-width="' + (s.bold ? 3 : 1.8) + '" stroke-linejoin="round"/>' +
        '<circle cx="' + X(s.c.last).toFixed(1) + '" cy="' + Y(s.c.total).toFixed(1) + '" r="' + (s.bold ? 4 : 3) + '" fill="' + s.color + '"/>';
    });
    g += '<line id="cl" x1="0" x2="0" y1="' + T + '" y2="' + (H - B) + '" stroke="#999" stroke-dasharray="3 3" style="display:none"/>' +
      '<rect class="ov" x="' + L + '" y="' + T + '" width="' + (W - L - R) + '" height="' + (H - T - B) + '" fill="transparent"/>';
    el.innerHTML = '<svg viewBox="0 0 ' + W + " " + H + '" width="100%" role="img" aria-label="' + Site.esc(opt.label || "Roll call votes by Congress") + '">' + g + "</svg>" +
      '<div class="ctip" style="display:none"></div>';
    var svg = el.querySelector("svg"), line = svg.querySelector("#cl"), tip = el.querySelector(".ctip");
    function move(e) {
      var r = svg.getBoundingClientRect(), px = (e.clientX - r.left) / r.width * W;
      var day = Math.max(FROM, Math.min(FROM + DAYS, FROM + Math.round((px - L) / (W - L - R) * DAYS)));
      line.setAttribute("x1", X(day)); line.setAttribute("x2", X(day)); line.style.display = "";
      tip.innerHTML = (opt.from != null ? "<b>" + new Date(Site.congressStart(opt.cg) + day * 86400000).toLocaleDateString(undefined, {month: "short", day: "numeric", year: "numeric", timeZone: "UTC"}) + "</b>" : "<b>Day " + day + "</b> <span>(about month " + (Math.floor(day / 30.4) + 1) + ")</span>") + series.map(function (s) {
        var past = day > s.c.last + 20 && s.live;
        return '<div><i style="background:' + s.color + '"></i>' + Site.esc(s.label) + ": <b>" + (past ? "—" : Site.countAt(s.c, day)) + "</b></div>";
      }).join("");
      tip.style.display = "block";
      var left = (e.clientX - r.left) + 12;
      if (left + tip.offsetWidth > r.width) left = e.clientX - r.left - tip.offsetWidth - 12;
      tip.style.left = Math.max(0, left) + "px"; tip.style.top = Math.max(0, e.clientY - r.top - 20) + "px";
    }
    var ov = svg.querySelector(".ov");
    ov.addEventListener("mousemove", move);
    ov.addEventListener("mouseleave", function () { line.style.display = "none"; tip.style.display = "none"; });
    ov.addEventListener("touchmove", function (e) { if (e.touches[0]) move(e.touches[0]); }, {passive: true});
  };
  /* load a cumulative series for every Congress that has data for one chamber */
  Site.chamberSeries = async function (ch, info, latest) {
    var list = (info ? info.congresses : []).filter(function (x) { return x.chambers.indexOf(ch) > -1; });
    var out = [];
    await Promise.all(list.map(async function (x, i) {
      try {
        var idx = await Site.json("data/" + ch + "/" + x.congress + "/index.json");
        out.push({cg: x.congress, label: Site.ordinal(x.congress) + " Congress", c: Site.cumulative(idx, x.congress), live: x.congress === latest});
      } catch (e) {}
    }));
    out.sort(function (a, b) { return b.cg - a.cg; });
    out.forEach(function (s, i) { s.color = Site.COLORS[i % Site.COLORS.length]; s.bold = s.cg === latest; });
    return out;
  };


  /* ---------- how alike two members voted ---------- */
  function sgn(c) { return "yYa".indexOf(c) > -1 ? 1 : "nNb".indexOf(c) > -1 ? -1 : 0; }
  Site.sgn = sgn;
  /* share of roll calls, where both cast a Yea or Nay, on which they voted the same way */
  Site.agree = function (a, b) {
    var same = 0, common = 0, n = Math.min(a.length, b.length);
    for (var i = 0; i < n; i++) {
      var x = sgn(a[i]), y = sgn(b[i]);
      if (x && y) { common++; if (x === y) same++; }
    }
    return {same: same, common: common, pct: common ? 100 * same / common : null};
  };
  Site.castCount = function (s) { var n = 0; for (var i = 0; i < s.length; i++) if (sgn(s[i])) n++; return n; };
  /* every other member in the same matrix, with agreement; pairs need at least half of this member's Yea/Nay votes in common */
  Site.similar = function (mx, id) {
    var mine = mx.members[id];
    if (!mine) return [];
    var need = Math.max(10, 0.5 * Site.castCount(mine)), out = [];
    Object.keys(mx.members).forEach(function (o) {
      if (o === id) return;
      var r = Site.agree(mine, mx.members[o]);
      if (r.common >= need) out.push({id: o, pct: r.pct, same: r.same, common: r.common});
    });
    return out;
  };


  /* ---------- Rep. You: the visitor's own picks, kept only in this browser ---------- */
  var YK = "oc-you-v1";
  function yload() { try { var d = JSON.parse(localStorage.getItem(YK) || "null"); if (d && d.v) return d; } catch (e) {} return {on: false, v: {}}; }
  function ysave(d) { try { localStorage.setItem(YK, JSON.stringify(d)); return true; } catch (e) { return false; } }
  Site.you = {
    on: function () { return !!yload().on; },
    setOn: function (b) { var d = yload(); d.on = !!b; ysave(d); },
    key: function (cg, ch, ss, roll) { return cg + "-" + ch + "-" + ss + "-" + roll; },
    get: function (cg, ch, ss, roll) { return yload().v[Site.you.key(cg, ch, ss, roll)] || 0; },
    set: function (cg, ch, ss, roll, val) { var d = yload(), k = Site.you.key(cg, ch, ss, roll); if (val) d.v[k] = val; else delete d.v[k]; ysave(d); },
    count: function (cg, ch) { var n = 0, p = cg + "-" + ch + "-", v = yload().v; Object.keys(v).forEach(function (k) { if (k.indexOf(p) === 0) n++; }); return n; },
    clear: function () { var d = yload(); d.v = {}; ysave(d); },
    /* the picks as a string in the same format as a matrix row: y / n / - for each roll call, in matrix order */
    vec: function (mx, cg, ch) {
      var v = yload().v;
      return mx.votes.map(function (r) { var x = v[Site.you.key(cg, ch, r[0], r[1])]; return x > 0 ? "y" : x < 0 ? "n" : "-"; }).join("");
    },
    csv: function () {
      var v = yload().v, rows = [["Congress", "Chamber", "Session", "Roll", "Vote"]];
      Object.keys(v).sort().forEach(function (k) { var p = k.split("-"); rows.push([p[0], p[1], p[2], p[3], v[k] > 0 ? "Yes" : "No"]); });
      return "\ufeff" + rows.map(function (r) { return r.join(","); }).join("\r\n") + "\r\n";
    },
    /* read a CSV exported by csv(); only rows for this Congress are kept. Returns {added, skipped} */
    importCsv: function (text, cg) {
      var d = yload(), added = 0, skipped = 0;
      String(text).replace(/^\ufeff/, "").split(/\r?\n/).forEach(function (line, i) {
        var c = line.split(",").map(function (x) { return x.trim().replace(/^"|"$/g, ""); });
        if (c.length < 5 || (i === 0 && isNaN(parseInt(c[0], 10)))) return;
        var ch = c[1].toLowerCase(), val = c[4].toLowerCase(), ss = parseInt(c[2], 10), roll = parseInt(c[3], 10);
        var yv = /^(yes|y|yea|1)$/.test(val) ? 1 : /^(no|n|nay|-1)$/.test(val) ? -1 : 0;
        if (parseInt(c[0], 10) !== cg || (ch !== "house" && ch !== "senate") || !ss || !roll || !yv) { skipped++; return; }
        d.v[Site.you.key(cg, ch, ss, roll)] = yv; added++;
      });
      d.on = true; ysave(d); return {added: added, skipped: skipped};
    }
  };

  window.Site = Site;
})();
