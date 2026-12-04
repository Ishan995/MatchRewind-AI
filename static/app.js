let allMatches = [];
let filteredMatches = [];
let matchData = null;
let states = [];
let i = 0;
let mark = 0;
let win = '20';
let spoilerShield = false;
let playbackSpeed = 1;
let timer = null;
let chartPoints = [];

const BASE_INTERVAL_MS = 650;

const $ = (id) => document.getElementById(id);
const rate = (r) => (r === null || r === undefined ? '—' : Number(r).toFixed(2));
const finished = (s) =>
  matchData && (s.runs >= matchData.target || s.w >= 10 || s.b >= matchData.total_balls);

const KNOWN_HEADINGS = new Set([
  'WHAT YOU MISSED',
  'BIGGEST TURNING POINT',
  'WHY IT MATTERS',
  'WHAT TO WATCH NEXT',
  'QUICK CATCH-UP (30s)',
]);

function showSkeleton(container, lineCount = 4) {
  const wrap = document.createElement('div');
  wrap.className = 'skeleton-group';
  for (let idx = 0; idx < lineCount; idx++) {
    const line = document.createElement('div');
    line.className = idx % 2 === 1 ? 'skeleton-line short' : 'skeleton-line';
    wrap.append(line);
  }
  container.replaceChildren(wrap);
}

function renderRecapText(container, text) {
  const grid = document.createElement('div');
  grid.className = 'insight-grid';
  const lines = String(text || '').split('\n');

  let currentCard = null;
  let currentList = null;

  const ensureCard = () => {
    if (!currentCard) {
      currentCard = document.createElement('div');
      currentCard.className = 'insight-card';
      grid.append(currentCard);
    }
    return currentCard;
  };

  for (const rawLine of lines) {
    const line = rawLine.trim();
    if (!line) {
      currentList = null;
      continue;
    }
    if (KNOWN_HEADINGS.has(line)) {
      currentList = null;
      currentCard = document.createElement('div');
      currentCard.className = 'insight-card';
      grid.append(currentCard);
      const h = document.createElement('h4');
      h.className = 'recap-heading';
      h.textContent = line;
      currentCard.append(h);
    } else if (line.startsWith('• ') || line.startsWith('- ')) {
      const card = ensureCard();
      if (!currentList) {
        currentList = document.createElement('ul');
        currentList.className = 'recap-list';
        card.append(currentList);
      }
      const li = document.createElement('li');
      li.textContent = line.slice(2);
      currentList.append(li);
    } else {
      currentList = null;
      const card = ensureCard();
      const p = document.createElement('p');
      p.className = 'recap-p';
      p.textContent = line;
      card.append(p);
    }
  }

  container.replaceChildren(grid);
}

function computeStartIndex(endIndex) {
  if (win === 'mark') {
    return Math.min(mark, endIndex);
  }
  const ballSeconds = matchData ? matchData.estimated_ball_seconds : 45;
  const estBalls = Math.floor((Number(win) * 60) / ballSeconds);
  const targetBall = Math.max(0, states[endIndex].b - estBalls);
  let idx = 0;
  for (let k = 0; k <= endIndex; k++) {
    if (states[k].b >= targetBall) {
      idx = k;
      break;
    }
  }
  return idx;
}

function render() {
  if (!matchData || !states.length) return;
  const s = states[i];
  const target = matchData.target;
  const totalBalls = matchData.total_balls;

  if (spoilerShield) {
    $('score').textContent = '•••/•';
    $('over').textContent = `${s.overs} / 20 overs · Spoiler Shield ON`;
    $('target').textContent = `${target} runs`;
    $('need').textContent = '•••';
    $('balls').textContent = '•••';
    $('crr').textContent = '•••';
    $('rr').textContent = '•••';
    $('progress').style.width = '0%';
    $('status').textContent = 'Score hidden (Spoiler Shield)';
    $('pressureBadge').textContent = 'Heuristic pressure hidden while Spoiler Shield is active';
  } else {
    $('score').textContent = `${s.runs}/${s.w}`;
    $('over').textContent = `${s.overs} / 20 overs · ${matchData.batting_team} batting`;
    $('target').textContent = `${target} runs`;
    $('need').textContent = Math.max(0, target - s.runs);
    $('balls').textContent = Math.max(0, totalBalls - s.b);
    $('crr').textContent = Number(s.crr || 0).toFixed(2);
    $('rr').textContent = rate(s.rrr);
    $('progress').style.width = `${Math.min(100, (s.runs / target) * 100)}%`;
    $('pressureBadge').textContent = `Heuristic pressure: ${Number(s.pressure || 0).toFixed(1)} / 100 · Not a win probability`;

    if (finished(s)) {
      if (s.runs >= target) {
        $('status').textContent = `${matchData.batting_team} wins by ${10 - s.w} wicket${10 - s.w === 1 ? '' : 's'}`;
      } else if (s.runs === target - 1) {
        $('status').textContent = 'Scores tied';
      } else {
        const margin = target - 1 - s.runs;
        $('status').textContent = `${matchData.bowling_team} wins by ${margin} run${margin === 1 ? '' : 's'}`;
      }
    } else {
      $('status').textContent = 'Chase in progress';
    }
  }

  $('lastEvent').textContent = i === 0 ? '0.0 ov · Chase ready to replay' : `${s.overs} ov · ${s.event_text}`;
  $('marked').textContent = `Left at ${states[mark].overs} overs`;
  $('prev').disabled = i <= 0;
  $('step').disabled = i >= states.length - 1;

  $('chart').classList.toggle('hidden', spoilerShield);
  $('shieldGraphNote').classList.toggle('hidden', !spoilerShield);
  if (spoilerShield) {
    $('chartTooltip').classList.add('hidden');
  }

  $('events').replaceChildren();
  if (spoilerShield) {
    $('eventsTitle').textContent = 'Missed deliveries (chronological)';
    $('eventsSubtitle').textContent = 'Revealed in order without score or future spoilers';
    const startIdx = Math.max(1, computeStartIndex(i) + 1);
    const feed = states.slice(startIdx, i + 1).slice(-8);
    for (const t of feed) {
      const e = document.createElement('div');
      e.className = 'event';
      const b = document.createElement('b');
      b.textContent = t.overs;
      const p = document.createElement('p');
      p.textContent = t.event_text;
      e.append(b, p);
      $('events').append(e);
    }
    if (!feed.length) {
      $('events').textContent = 'Advance the replay to reveal deliveries chronologically.';
    }
  } else {
    $('eventsTitle').textContent = 'Turning points';
    $('eventsSubtitle').textContent = 'Context-aware wickets, sixes, and high-pressure boundaries';
    const turning = states
      .slice(1, i + 1)
      .filter((t) => t.turning_point)
      .reverse()
      .slice(0, 5);

    for (const t of turning) {
      const e = document.createElement('div');
      e.className = 'event';
      const b = document.createElement('b');
      b.textContent = t.overs;
      const p = document.createElement('p');
      const deltaStr = t.pressure_delta > 0 ? `+${t.pressure_delta}` : `${t.pressure_delta}`;
      p.textContent = `${t.event_text} · ${t.runs}/${t.w} · RRR ${rate(t.rrr)} (ΔP ${deltaStr})`;
      e.append(b, p);
      $('events').append(e);
    }
    if (!turning.length) {
      $('events').textContent = 'No major turning points yet.';
    }
  }

  if (!spoilerShield) {
    draw();
  }
}

function draw() {
  const c = $('chart');
  const g = c.getContext('2d');
  const w = c.width;
  const h = c.height;
  g.clearRect(0, 0, w, h);
  chartPoints = [];
  if (!states.length) return;

  const slice = states.slice(0, i + 1);
  const v = slice.map((s) => s.rrr);
  const validRates = v.filter((x) => x !== null && x !== undefined);
  const max = Math.max(12, ...validRates);
  const totalBalls = matchData ? matchData.total_balls : 120;

  g.font = '15px system-ui';
  g.strokeStyle = '#303d46';
  g.lineWidth = 1;
  g.fillStyle = '#9baeb9';

  for (const f of [0, 0.5, 1]) {
    const y = 15 + (1 - f) * (h - 45);
    g.beginPath();
    g.moveTo(45, y);
    g.lineTo(w - 12, y);
    g.stroke();
    g.fillText((max * f).toFixed(1), 0, y + 5);
  }

  g.strokeStyle = '#aaf078';
  g.lineWidth = 3.5;
  g.beginPath();
  let started = false;
  let lastX = null;
  let lastY = null;

  slice.forEach((st) => {
    const r = st.rrr;
    if (r === null || r === undefined) return;
    const x = 45 + (st.b / Math.max(1, totalBalls)) * (w - 60);
    const y = 15 + (1 - r / max) * (h - 45);
    chartPoints.push({ x, y, st });
    if (!started) {
      g.moveTo(x, y);
      started = true;
    } else {
      g.lineTo(x, y);
    }
    lastX = x;
    lastY = y;
  });
  g.stroke();

  slice.forEach((st, idx) => {
    if (idx === 0 || !st.turning_point || st.rrr === null || st.rrr === undefined) return;
    const x = 45 + (st.b / Math.max(1, totalBalls)) * (w - 60);
    const y = 15 + (1 - st.rrr / max) * (h - 45);
    g.fillStyle = st.is_wicket ? '#ff6b6b' : '#aaf078';
    g.beginPath();
    g.arc(x, y, st.is_wicket ? 4.5 : 3.5, 0, Math.PI * 2);
    g.fill();
  });

  if (lastX !== null && lastY !== null) {
    g.fillStyle = '#edf3f5';
    g.beginPath();
    g.arc(lastX, lastY, 5, 0, Math.PI * 2);
    g.fill();
  }

  g.fillStyle = '#9baeb9';
  g.fillText('0 overs', 45, h - 5);
  g.fillText('20 overs', w - 80, h - 5);
}

$('chart').addEventListener('mousemove', (e) => {
  if (spoilerShield || !chartPoints.length) return;
  const c = $('chart');
  const rect = c.getBoundingClientRect();
  const scaleX = c.width / rect.width;
  const scaleY = c.height / rect.height;
  const mx = (e.clientX - rect.left) * scaleX;
  const my = (e.clientY - rect.top) * scaleY;

  let nearest = null;
  let bestDist = Infinity;
  for (const pt of chartPoints) {
    const d = Math.hypot(pt.x - mx, pt.y - my);
    if (d < bestDist) {
      bestDist = d;
      nearest = pt;
    }
  }

  const tip = $('chartTooltip');
  if (!nearest || bestDist > 42) {
    tip.classList.add('hidden');
    return;
  }

  const st = nearest.st;
  tip.replaceChildren();
  const line1 = document.createElement('strong');
  line1.textContent = `${st.overs} ov · ${st.runs}/${st.w}`;
  const line2 = document.createElement('div');
  line2.textContent = `RRR ${rate(st.rrr)} · CRR ${Number(st.crr).toFixed(2)} · Pressure ${st.pressure}/100`;
  const line3 = document.createElement('div');
  line3.style.color = '#aaf078';
  line3.textContent = st.event_text;
  tip.append(line1, line2, line3);

  const leftPx = Math.min(rect.width - 210, Math.max(8, e.clientX - rect.left + 12));
  const topPx = Math.max(8, e.clientY - rect.top - 58);
  tip.style.left = `${leftPx}px`;
  tip.style.top = `${topPx}px`;
  tip.classList.remove('hidden');
});

$('chart').addEventListener('mouseleave', () => {
  $('chartTooltip').classList.add('hidden');
});

function advance() {
  if (i < states.length - 1) {
    i++;
    render();
  } else {
    stop();
  }
}

function rewindStep() {
  stop();
  if (i > 0) {
    i--;
    render();
  }
}

function stop() {
  clearInterval(timer);
  timer = null;
  $('play').textContent = '▶ Play replay';
}

function selectWindow() {
  document.querySelectorAll('[data-w]').forEach((b) => {
    b.classList.toggle('active', b.dataset.w === win);
  });
}

function showError(container, message) {
  const box = document.createElement('div');
  box.className = 'error-box';
  box.textContent = message;
  container.replaceChildren(box);
}

function getIntervalMs() {
  return Math.max(120, Math.round(BASE_INTERVAL_MS / playbackSpeed));
}

function startPlayback() {
  clearInterval(timer);
  if (i >= states.length - 1) {
    i = 0;
    render();
  }
  timer = setInterval(advance, getIntervalMs());
  $('play').textContent = 'Ⅱ Pause';
}

$('play').onclick = () => {
  if (timer) {
    stop();
    return;
  }
  startPlayback();
};

$('speedSelect').onchange = (e) => {
  playbackSpeed = Number(e.target.value) || 1;
  if (timer) {
    startPlayback();
  }
};

$('dismissGuide').onclick = () => {
  $('guideBanner').classList.add('hidden');
};

$('prev').onclick = rewindStep;
$('step').onclick = advance;

$('reset').onclick = () => {
  stop();
  i = 0;
  mark = 0;
  render();
  $('recap').textContent = 'Replay reset. Choose a window to catch up.';
  $('source').textContent = 'Rule-based summary · Historical replay (Cricsheet data)';
  $('askAnswer').textContent = '';
  $('askSource').textContent = '';
};

$('mark').onclick = () => {
  mark = i;
  win = 'mark';
  selectWindow();
  render();
};

$('shieldBtn').onclick = () => {
  spoilerShield = !spoilerShield;
  $('shieldBtn').textContent = `🛡 Spoiler Shield: ${spoilerShield ? 'ON' : 'OFF'}`;
  $('shieldBtn').classList.toggle('active', spoilerShield);
  $('shieldBtn').setAttribute('aria-pressed', String(spoilerShield));
  render();
};

document.querySelectorAll('[data-w]').forEach((b) => {
  b.onclick = () => {
    win = b.dataset.w;
    selectWindow();
  };
});

async function requestRecap(quick) {
  if (!matchData) return;
  stop();
  const end = i;
  const start = computeStartIndex(end);
  const mode = $('mode').value;

  $('generate').disabled = true;
  $('quickGenerate').disabled = true;
  if (quick) {
    $('quickGenerate').textContent = '⚡ Generating…';
  } else {
    $('generate').textContent = '✦ Generating…';
  }
  $('source').textContent = 'Generating catch-up summary…';
  showSkeleton($('recap'), quick ? 3 : 5);

  try {
    const res = await fetch('/api/recap', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        match_id: matchData.id,
        start_index: start,
        end_index: end,
        mode,
        quick
      })
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderRecapText($('recap'), data.recap);
    const estNote = win === 'mark' ? '' : ' (estimated time window)';
    $('source').textContent = `${data.source} · ${data.start_overs}–${data.end_overs} overs${estNote}`;
  } catch (err) {
    showError($('recap'), 'Could not load catch-up summary. Check that the local FastAPI server is running and try again.');
    $('source').textContent = `Request failed (${err.message})`;
  } finally {
    $('generate').disabled = false;
    $('quickGenerate').disabled = false;
    $('generate').textContent = '✦ Catch me up';
    $('quickGenerate').textContent = '⚡ 30s Quick';
  }
}

$('generate').onclick = () => requestRecap(false);
$('quickGenerate').onclick = () => requestRecap(true);

async function askMatch(questionText) {
  if (!matchData) return;
  const q = questionText.trim();
  if (q.length < 2) return;

  $('askBtn').disabled = true;
  $('askBtn').textContent = 'Asking…';
  $('askSource').textContent = 'Querying match context up to current over…';
  showSkeleton($('askAnswer'), 2);

  try {
    const res = await fetch('/api/ask', {
      method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({
        match_id: matchData.id,
        current_index: i,
        question: q,
        mode: $('mode').value
      })
    });
    if (!res.ok) throw new Error(`HTTP ${res.status}`);
    const data = await res.json();
    renderRecapText($('askAnswer'), data.answer);
    $('askSource').textContent = data.source;
  } catch (err) {
    showError($('askAnswer'), 'Could not answer right now. Check that the local FastAPI server is running and try again.');
    $('askSource').textContent = `Request failed (${err.message})`;
  } finally {
    $('askBtn').disabled = false;
    $('askBtn').textContent = 'Ask';
  }
}

$('askBtn').onclick = () => askMatch($('askInput').value);
$('askInput').addEventListener('keydown', (e) => {
  if (e.key === 'Enter') {
    e.preventDefault();
    askMatch($('askInput').value);
  }
});
document.querySelectorAll('#askChips .chip').forEach((btn) => {
  btn.onclick = () => {
    $('askInput').value = btn.dataset.q;
    askMatch(btn.dataset.q);
  };
});

function applyMatchFilters() {
  const q = $('matchSearch').value.trim().toLowerCase();
  const season = $('seasonFilter').value;
  const team = $('teamFilter').value;

  filteredMatches = allMatches.filter((m) => {
    if (season && m.season !== season) return false;
    if (team && m.batting_team !== team && m.bowling_team !== team) return false;
    if (q) {
      const hay = `${m.label} ${m.venue} ${m.season}`.toLowerCase();
      if (!hay.includes(q)) return false;
    }
    return true;
  });

  const select = $('matchSelect');
  const prevId = select.value;
  select.replaceChildren();

  for (const m of filteredMatches) {
    const opt = document.createElement('option');
    opt.value = m.id;
    opt.textContent = m.close_finish ? `★ ${m.label}` : m.label;
    select.append(opt);
  }

  $('matchCount').textContent = `${filteredMatches.length} of ${allMatches.length}`;
  if (filteredMatches.length > 0) {
    const nextId = filteredMatches.some((m) => m.id === prevId) ? prevId : filteredMatches[0].id;
    select.value = nextId;
    if (!matchData || matchData.id !== nextId) {
      loadMatch(nextId);
    }
  }
}

$('matchSearch').oninput = applyMatchFilters;
$('seasonFilter').onchange = applyMatchFilters;
$('teamFilter').onchange = applyMatchFilters;

async function loadMatch(matchId) {
  stop();
  const res = await fetch(`/api/match?match_id=${encodeURIComponent(matchId)}`);
  if (!res.ok) return;
  matchData = await res.json();
  states = matchData.states || [];
  i = 0;
  mark = 0;
  const closeTag = matchData.close_finish ? ' · ★ Close Finish' : '';
  $('matchMeta').textContent = `${matchData.title} · Season ${matchData.season} · ${matchData.venue}${closeTag}`;
  $('recap').textContent = 'Choose how long you were away and catch up on the moments that matter.';
  $('source').textContent = 'Rule-based summary · Historical replay (Cricsheet data)';
  $('askAnswer').textContent = '';
  $('askSource').textContent = '';
  render();
}

$('matchSelect').onchange = (e) => {
  loadMatch(e.target.value);
};

async function init() {
  try {
    const healthRes = await fetch('/api/health');
    if (healthRes.ok) {
      const health = await healthRes.json();
      $('libraryBadge').textContent = `${health.matches_loaded} IPL Close Chases`;
      $('engineStatus').textContent = health.gemini_configured
        ? `Gemini AI active (${health.gemini_model}) with automatic caching, rate limiting, and rule-based fallback.`
        : `Rule-based fallback active (add GEMINI_API_KEY in .env to enable ${health.gemini_model}).`;
    }
  } catch {
    $('engineStatus').textContent = 'Rule-based fallback active.';
  }

  const res = await fetch('/api/matches');
  if (!res.ok) return;
  const data = await res.json();
  allMatches = data.matches || [];

  const seasonSelect = $('seasonFilter');
  for (const s of data.seasons || []) {
    const opt = document.createElement('option');
    opt.value = s;
    opt.textContent = `Season ${s}`;
    seasonSelect.append(opt);
  }

  const teamSelect = $('teamFilter');
  for (const t of data.teams || []) {
    const opt = document.createElement('option');
    opt.value = t;
    opt.textContent = t;
    teamSelect.append(opt);
  }

  applyMatchFilters();
}

init();
