#!/usr/bin/env node
'use strict';

/**
 * Automated Headless Browser Scout (`scripts/browser_scout.js`).
 *
 * Launches a single Playwright headless Chromium/Chrome session to gather
 * fresh job leads concurrently from public job search pages that do not
 * require bypassing CAPTCHAs or login walls:
 *   - TheLadders ($100K+) (emits leads flagged require_direct_ats=true)
 *   - ZipRecruiter
 *   - BuiltIn Remote
 *   - SimplyHired
 *   - Hiring.cafe (search cards only, flagged require_direct_ats=true)
 *
 * Ethical & Safety Guarantees:
 *   - Never clicks through, waits out, solves, or bypasses CAPTCHAs,
 *     Cloudflare Turnstile challenges, or login/authwalls.
 *   - Any gated/403/999 response immediately skips that board cleanly and
 *     records `status: "gated_skipped"`.
 *   - Strictly closes browser/context before exiting under a hard deadline.
 */

const fs = require('fs');

function loadPlaywright() {
  try {
    return require('playwright');
  } catch (_) {
    try {
      return require('@playwright/test');
    } catch (_2) {
      return null;
    }
  }
}

const DEFAULT_QUERIES = [
  'Site Reliability Engineer',
  'Quality Engineering Lead',
  'Solutions Engineer Implementation',
];

const DEFAULT_BOARDS = [
  'ladders',
  'ziprecruiter',
  'builtin',
  'simplyhired',
  'hiringcafe',
];

const USER_AGENT =
  'Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36';

function parseArgs(argv) {
  const opts = {
    queries: [...DEFAULT_QUERIES],
    boards: [...DEFAULT_BOARDS],
    careersUrls: [],
    maxPerBoard: 18,
    deadlineMs: 42000,
  };
  for (let i = 0; i < argv.length; i += 1) {
    const arg = argv[i];
    if (arg === '--queries-json' && argv[i + 1]) {
      try {
        const parsed = JSON.parse(argv[i + 1]);
        if (Array.isArray(parsed)) {
          const clean = parsed.map((q) => String(q || '').trim()).filter(Boolean);
          if (clean.length) opts.queries = clean.slice(0, 4);
        }
      } catch (_) {}
      i += 1;
    } else if (arg === '--careers-urls-json' && argv[i + 1]) {
      try {
        const parsed = JSON.parse(argv[i + 1]);
        if (Array.isArray(parsed)) {
          for (const u of parsed) {
            const s = String(u || '').trim();
            if (s && !opts.careersUrls.includes(s)) opts.careersUrls.push(s);
          }
        }
      } catch (_) {}
      i += 1;
    } else if (arg === '--careers-url' && argv[i + 1]) {
      const s = String(argv[i + 1] || '').trim();
      if (s && !opts.careersUrls.includes(s)) opts.careersUrls.push(s);
      i += 1;
    } else if (arg === '--query' && argv[i + 1]) {
      const q = String(argv[i + 1] || '').trim();
      if (q) opts.queries = [q];
      i += 1;
    } else if (arg === '--boards' && argv[i + 1]) {
      const b = String(argv[i + 1] || '')
        .split(',')
        .map((x) => x.trim().toLowerCase())
        .filter(Boolean);
      if (b.length) opts.boards = b;
      i += 1;
    } else if (arg === '--max-per-board' && argv[i + 1]) {
      const n = parseInt(argv[i + 1], 10);
      if (Number.isFinite(n) && n > 0) opts.maxPerBoard = Math.min(n, 40);
      i += 1;
    } else if (arg === '--deadline-ms' && argv[i + 1]) {
      const ms = parseInt(argv[i + 1], 10);
      if (Number.isFinite(ms) && ms >= 5000) opts.deadlineMs = Math.min(ms, 90000);
      i += 1;
    }
  }
  return opts;
}

function normalizeSalaryK(text) {
  if (!text) return '';
  const mRange = String(text).match(/\$?\s*(\d{2,3})\s*[kK]\s*[—–-]\s*\$?\s*(\d{2,3})\s*[kK]/);
  if (mRange) {
    const lo = parseInt(mRange[1], 10) * 1000;
    const hi = parseInt(mRange[2], 10) * 1000;
    if (lo >= 30000 && hi >= lo && hi <= 999000) {
      return `$${lo.toLocaleString('en-US')} - $${hi.toLocaleString('en-US')}`;
    }
  }
  const mSingle = String(text).match(/\$(\d{2,3})\s*[kK](?:\s*\/\s*yr|\b)/);
  if (mSingle) {
    const val = parseInt(mSingle[1], 10) * 1000;
    if (val >= 30000 && val <= 999000) {
      return `$${val.toLocaleString('en-US')}`;
    }
  }
  const mHourly = String(text).match(/\$\d+(?:\.\d{1,2})?\s*[-–]\s*\$\d+(?:\.\d{1,2})?\s*\/\s*hr/i);
  if (mHourly) return mHourly[0];
  return '';
}

function extractLaddersCompany(url, title, location) {
  try {
    const path = new URL(url).pathname || '';
    const m = path.match(/\/job\/([^/?#]+)/i);
    if (!m) return '';
    let slug = m[1].replace(/_\d+$/, '').toLowerCase();
    slug = slug.replace(/(?:-(?:virtual-travel|work-from-home|united-states|remote))+(?:-in-[a-z0-9-]+)?$/i, '');

    if (location) {
      const locSlug = String(location)
        .toLowerCase()
        .replace(/\bremote\b/g, ' ')
        .replace(/[^a-z0-9]+/g, '-')
        .replace(/^-+|-+$/g, '');
      if (locSlug && slug.endsWith('-' + locSlug)) {
        slug = slug.slice(0, -(locSlug.length + 1));
      }
      for (const piece of String(location).split(/[,|·]+/)) {
        const pSlug = piece
          .toLowerCase()
          .replace(/[^a-z0-9]+/g, '-')
          .replace(/^-+|-+$/g, '');
        if (pSlug && pSlug.length >= 2 && slug.endsWith('-' + pSlug)) {
          slug = slug.slice(0, -(pSlug.length + 1));
        }
      }
    }

    const titleSlug = String(title || '')
      .toLowerCase()
      .replace(/[^a-z0-9]+/g, '-')
      .replace(/^-+|-+$/g, '');
    if (titleSlug && slug.startsWith(titleSlug + '-')) {
      slug = slug.slice(titleSlug.length + 1);
    } else if (titleSlug) {
      const sToks = slug.split('-').filter(Boolean);
      const tToks = titleSlug.split('-').filter(Boolean);
      let idx = 0;
      while (idx < tToks.length && idx < sToks.length && sToks[idx] === tToks[idx]) {
        idx += 1;
      }
      if (idx > 0 && idx < sToks.length) {
        slug = sToks.slice(idx).join('-');
      }
    }

    slug = slug.replace(/^(?:i{1,3}|iv|sre|remote)-+/, '').replace(/^-+|-+$/g, '');
    if (!slug || slug.length < 2) return '';
    return slug
      .split('-')
      .filter(Boolean)
      .map((w) => (w.length <= 3 && /^(llc|inc|ai|io|us|ecs)$/.test(w) ? w.toUpperCase() : w[0].toUpperCase() + w.slice(1)))
      .join(' ');
  } catch (_) {
    return '';
  }
}

async function detectPageGate(page, response) {
  const status = response ? response.status() : 0;
  const finalUrl = page.url() || '';
  if (status === 403 || status === 429 || status === 999) {
    return `http_${status}`;
  }
  if (/\/(?:authwall|challenge|captcha|cdn-cgi\/challenge)/i.test(finalUrl)) {
    return 'url_gate';
  }
  const probe = await page.evaluate(() => {
    const title = (document.title || '').toLowerCase();
    const bodyText = (document.body ? document.body.innerText : '') || '';
    const low = bodyText.slice(0, 2000).toLowerCase();
    const hasChallengeDom = Boolean(
      document.querySelector('iframe[src*="turnstile"], iframe[src*="captcha"], iframe[src*="hcaptcha"], #challenge-running, #cf-challenge-running')
    );
    return { title, low, textLen: bodyText.trim().length, hasChallengeDom };
  });
  if (probe.hasChallengeDom) return 'challenge_dom';
  const hay = `${probe.title} ${probe.low}`;
  if (hay.includes('just a moment')) return 'cloudflare_just_a_moment';
  if (hay.includes('additional verification required')) return 'cloudflare_verification';
  if (hay.includes('verify you are human')) return 'human_verification';
  if (hay.includes('attention required')) return 'cloudflare_attention';
  if (hay.includes('access denied')) return 'access_denied';
  if (hay.includes('captcha') && probe.textLen < 2500) return 'captcha_page';
  if (probe.low.includes('sign in') && probe.low.includes('join now') && probe.textLen < 700) {
    return 'login_wall';
  }
  return '';
}

async function waitForSelectorSafe(page, selector, timeoutMs) {
  try {
    await page.waitForSelector(selector, { timeout: timeoutMs });
  } catch (_) {}
}

async function extractLadders(page) {
  await waitForSelectorSafe(page, 'a[href*="/job/"]', 4500);
  await page.waitForTimeout(800);
  const raw = await page.evaluate(() => {
    const out = [];
    const seen = new Set();
    for (const a of document.querySelectorAll('a[href*="/job/"]')) {
      const title = (a.innerText || '').trim();
      const href = (a.href || '').split('?')[0];
      if (!title || title.length < 4 || !href || seen.has(href)) continue;
      seen.add(href);
      let card = a;
      for (let i = 0; i < 6 && card.parentElement; i += 1) {
        const parent = card.parentElement;
        if (parent.querySelectorAll('a[href*="/job/"]').length > 1) break;
        card = parent;
        if ((card.innerText || '').length > 140) break;
      }
      const lines = ((card ? card.innerText : '') || '')
        .split('\n')
        .map((s) => s.trim())
        .filter(Boolean)
        .slice(0, 12);
      out.push({ title, url: href, lines });
      if (out.length >= 25) break;
    }
    return out;
  });

  return raw.map((item) => {
    const lines = item.lines || [];
    const salLine = lines.find((l) => /\$\d{2,3}K/i.test(l)) || '';
    const locLine =
      lines.find((l) => /\bremote\b|\bvirtual\b/i.test(l) && l !== item.title) ||
      lines.find((l) => /,\s*[A-Z]{2}\b/.test(l)) ||
      'Remote';
    const posted = lines.find((l) => /^(?:today|yesterday|\d+\s*(?:d|day|days|hr|hours?|wk|weeks?)\s*ago)$/i.test(l)) || '';
    const snipLines = lines.filter(
      (l) => l !== item.title && l !== salLine && l !== locLine && l !== posted && l.length > 25
    );
    const normLoc = /^remote$/i.test(locLine)
      ? 'Remote (United States)'
      : /remote in\s+(.+)/i.test(locLine)
      ? `Remote (${locLine.replace(/^.*remote in\s+/i, '').trim()})`
      : locLine;
    const company = extractLaddersCompany(item.url, item.title, locLine);
    return {
      board: 'ladders',
      board_label: 'Ladders ($100K+)',
      require_direct_ats: true,
      company,
      company_domain: '',
      title: item.title,
      location: normLoc,
      salary: normalizeSalaryK(salLine),
      posted_at: posted,
      snippet: snipLines.join(' ').slice(0, 800),
      url: item.url,
    };
  });
}

async function extractHiringCafe(page) {
  await waitForSelectorSafe(page, 'a[href*="/job/"]', 5000);
  await page.waitForTimeout(1000);
  const raw = await page.evaluate(() => {
    const out = [];
    const seen = new Set();
    for (const a of document.querySelectorAll('a[href*="/job/"]')) {
      const jobHref = a.href || '';
      if (!jobHref || seen.has(jobHref)) continue;
      seen.add(jobHref);
      let card = a;
      for (let i = 0; i < 8 && card.parentElement; i += 1) {
        const parent = card.parentElement;
        const jobLinks = parent.querySelectorAll('a[href*="/job/"]').length;
        if (jobLinks > 1) break;
        card = parent;
        if ((card.innerText || '').length > 220) break;
      }
      const orgLink = card ? card.querySelector('a[href*="/org/"]') : null;
      let domain = '';
      if (orgLink && orgLink.href) {
        const m = orgLink.href.match(/\/org\/([^/?#]+)/i);
        if (m) domain = decodeURIComponent(m[1]).toLowerCase();
      }
      const lines = ((card ? card.innerText : '') || '')
        .split('\n')
        .map((s) => s.trim())
        .filter(Boolean)
        .slice(0, 14);
      out.push({ domain, lines });
      if (out.length >= 25) break;
    }
    return out;
  });

  const jobs = [];
  for (const item of raw) {
    const lines = item.lines || [];
    const title = lines.find(
      (l) =>
        l.length >= 5 &&
        !/^(?:\d+(?:mo|w|d|h)|remote|hybrid|onsite|full time|part time|contract|job posting|view all|see how many)/i.test(l) &&
        !/^\$\d/.test(l) &&
        !/^\d+\+?\s*yoe/i.test(l)
    );
    if (!title) continue;

    let company = '';
    const descLine = lines.find((l) => {
      if (l === title || /^\d+\+?\s*yoe/i.test(l)) return false;
      return /^[A-Za-z0-9.&'’ -]{2,65}?(?:(?:NASDAQ|NYSE|TSX|LSE)\s*:\s*[A-Z0-9.-]+)?\s*:\s+\S/.test(l);
    });
    if (descLine) {
      const colonIdx = descLine.indexOf(': ');
      if (colonIdx > 1) {
        let candidate = descLine.slice(0, colonIdx).trim();
        candidate = candidate.replace(/(?:NASDAQ|NYSE|TSX|LSE)\s*:\s*[A-Z0-9.-]+\s*$/i, '').trim();
        candidate = candidate.replace(/(?:NASDAQ|NYSE|TSX|LSE)\s*$/i, '').trim();
        if (candidate && candidate.length <= 60) company = candidate;
      }
    }
    if (!company && item.domain) {
      const stem = item.domain.split('.')[0] || '';
      if (stem.length >= 2) {
        company = stem[0].toUpperCase() + stem.slice(1);
      }
    }
    if (!company) continue;

    const salLine = lines.find((l) => /\$\d{2,3}\s*k/i.test(l)) || '';
    const hasRemote = lines.some((l) => /\bremote\b/i.test(l));
    const geoLine =
      lines.find(
        (l) =>
          l !== title &&
          !/^\d+(?:mo|w|d|h)$/i.test(l) &&
          !/^\$/.test(l) &&
          !/^(?:remote|hybrid|onsite|full time|part time|contract|job posting|view all|see how many)/i.test(l) &&
          !l.includes(': ') &&
          (/\b(?:united states|usa|us)\b/i.test(l) || /,\s*[A-Z][a-z]+/.test(l))
      ) || 'United States';
    const location = hasRemote
      ? /remote/i.test(geoLine)
        ? geoLine
        : `Remote (${geoLine})`
      : geoLine;
    const snippet = lines
      .filter((l) => l !== title && !/^(?:job posting|view all|see how many)/i.test(l))
      .join(' | ')
      .slice(0, 800);

    jobs.push({
      board: 'hiringcafe',
      board_label: 'Hiring.cafe',
      require_direct_ats: true,
      company,
      company_domain: item.domain || '',
      title,
      location,
      salary: normalizeSalaryK(salLine),
      posted_at: lines.find((l) => /^\d+(?:mo|w|d|h)$/i.test(l)) || '',
      snippet,
      url: '', // Intentionally blank: Hiring.cafe detail pages are gated; resolve Direct ATS only.
    });
  }
  return jobs;
}

async function extractZipRecruiter(page) {
  await waitForSelectorSafe(page, 'article[data-testid^="job-card-"]', 4500);
  await page.waitForTimeout(800);
  const raw = await page.evaluate(() => {
    const out = [];
    for (const art of document.querySelectorAll('article[data-testid^="job-card-"]')) {
      const tid = art.getAttribute('data-testid') || '';
      const jobKey = tid.replace(/^job-card-/, '');
      const hEl = art.querySelector('h2, h3');
      const compEl = art.querySelector('a[data-testid="job-card-company"], a[href*="/co/"]');
      const title = (hEl ? hEl.innerText : '').trim();
      const company = (compEl ? compEl.innerText : '').trim();
      if (!title || !company) continue;
      const lines = (art.innerText || '')
        .split('\n')
        .map((s) => s.trim())
        .filter(Boolean)
        .slice(0, 10);
      out.push({ jobKey, title, company, lines });
      if (out.length >= 25) break;
    }
    return out;
  });

  return raw.map((item) => {
    const lines = item.lines || [];
    const locLine =
      lines.find(
        (l) =>
          l !== item.title &&
          l !== item.company &&
          (/·\s*(?:remote|on-site|hybrid)/i.test(l) || /,\s*[A-Z]{2}\b/.test(l))
      ) || 'Remote';
    const salLine = lines.find((l) => l !== item.title && /\$\d/.test(l)) || '';
    const snippet = lines.filter((l) => l !== item.title && l !== item.company).join(' · ').slice(0, 600);
    const searchUrl =
      'https://www.ziprecruiter.com/jobs-search?search=' +
      encodeURIComponent(`${item.title} ${item.company}`) +
      '&location=Remote' +
      (item.jobKey ? `&lvk=${encodeURIComponent(item.jobKey)}` : '');
    return {
      board: 'ziprecruiter',
      board_label: 'ZipRecruiter',
      require_direct_ats: false,
      company: item.company,
      company_domain: '',
      title: item.title,
      location: locLine,
      salary: normalizeSalaryK(salLine),
      posted_at: '',
      snippet,
      url: searchUrl,
    };
  });
}

async function extractBuiltIn(page) {
  await waitForSelectorSafe(page, '[data-id="job-card"]', 4500);
  await page.waitForTimeout(800);
  const raw = await page.evaluate(() => {
    const out = [];
    for (const c of document.querySelectorAll('[data-id="job-card"]')) {
      const titleEl = c.querySelector('[data-id="job-card-title"], a[href*="/job/"]');
      const compEl = c.querySelector('[data-id="company-title"], a[href*="/company/"]');
      const title = (titleEl ? titleEl.innerText : '').trim();
      const url = titleEl ? titleEl.href || '' : '';
      const lines = (c.innerText || '')
        .split('\n')
        .map((s) => s.trim())
        .filter(Boolean)
        .slice(0, 12);
      const company = ((compEl ? compEl.innerText : '') || (lines[0] && lines[0] !== title ? lines[0] : '')).trim();
      if (!title || !company || !url) continue;
      out.push({ title, company, url, lines });
      if (out.length >= 25) break;
    }
    return out;
  });

  const NON_US_GEO_RE =
    /\b(india|bengaluru|bangalore|pune|hyderabad|mumbai|chennai|gurugram|noida|united kingdom|london|germany|berlin|munich|france|paris|canada|toronto|vancouver|australia|sydney|melbourne|ireland|dublin|netherlands|amsterdam|poland|spain|italy|brazil|mexico|singapore|japan|emea|apac|latam)\b/i;

  return raw
    .filter((item) => {
      const joined = (item.lines || []).join(' ');
      if (NON_US_GEO_RE.test(joined) || NON_US_GEO_RE.test(item.title || '')) return false;
      // BuiltIn global multi-location hybrid cards ("In-Office or Remote · 7 Locations") without a US state/USA
      // frequently hide international-only roles (e.g., PUMA India)
      const hasUsGeo = /,\s*[A-Z]{2}\b|\bUSA\b|\bUnited States\b/i.test(joined);
      const isMultiLocHybrid = /\bIn-Office or Remote\b/i.test(joined) && /\b\d+\s+Locations?\b/i.test(joined);
      if (isMultiLocHybrid && !hasUsGeo) return false;
      return true;
    })
    .map((item) => {
      const lines = item.lines || [];
      const salLine = lines.find((l) => /\d{2,3}\s*K/i.test(l)) || '';
      const geoLine = lines.find((l) => /,\s*[A-Z]{2}\b|,\s*USA\b/i.test(l) && l !== item.title) || '';
      const isRemote = lines.some((l) => /\bremote\b/i.test(l));
      const location = isRemote
        ? geoLine
          ? `Remote (${geoLine})`
          : 'Remote (United States)'
        : geoLine || 'United States';
      const posted = lines.find((l) => /\b\d+\s+days?\s+ago\b|\btoday\b|\byesterday\b/i.test(l)) || '';
      return {
      board: 'builtin',
      board_label: 'BuiltIn',
      require_direct_ats: false,
      company: item.company,
      company_domain: '',
      title: item.title,
      location,
      salary: normalizeSalaryK(salLine),
      posted_at: posted,
      snippet: lines.filter((l) => l !== item.title && l !== item.company).join(' · ').slice(0, 700),
      url: item.url.split('?')[0],
    };
  });
}

async function extractSimplyHired(page) {
  await waitForSelectorSafe(page, 'h2 a[href*="/job/"], #__NEXT_DATA__', 4500);
  await page.waitForTimeout(800);
  const raw = await page.evaluate(() => {
    const results = [];
    const seen = new Set();

    // Try structured Next.js payload first if populated
    const nd = document.getElementById('__NEXT_DATA__');
    if (nd) {
      try {
        const data = JSON.parse(nd.textContent || '{}');
        const arr = data?.props?.pageProps?.jobs;
        if (Array.isArray(arr) && arr.length) {
          for (const j of arr.slice(0, 25)) {
            const key = String(j.jobKey || j.id || '').trim();
            const title = String(j.title || '').trim();
            const company = String(j.company || j.companyName || '').trim();
            const url = key ? `https://www.simplyhired.com/job/${encodeURIComponent(key)}` : '';
            if (!title || !company || !url || seen.has(url)) continue;
            seen.add(url);
            results.push({
              title,
              company,
              location: String(j.location || j.formattedLocation || 'Remote').trim(),
              salary: String(j.salary || j.salaryText || '').trim(),
              posted_at: String(j.relativeTime || j.date || '').trim(),
              snippet: String(j.snippet || '').trim(),
              url,
            });
          }
        }
      } catch (_) {}
    }

    if (results.length) return { mode: 'next_data', items: results };

    // Reliable DOM card extraction fallback
    for (const h2 of document.querySelectorAll('h2')) {
      const a = h2.querySelector('a[href*="/job/"]');
      if (!a) continue;
      const title = (a.innerText || '').trim();
      const url = (a.href || '').split('?')[0];
      if (!title || !url || seen.has(url)) continue;
      seen.add(url);
      let card = h2;
      for (let i = 0; i < 5 && card.parentElement; i += 1) {
        card = card.parentElement;
        if (card.tagName === 'LI' || card.tagName === 'ARTICLE') break;
      }
      const lines = ((card ? card.innerText : '') || '')
        .split('\n')
        .map((s) => s.trim())
        .filter(Boolean)
        .slice(0, 12);
      const compLocLine = lines.find((l) => l !== title && /—|\u00a0-|\s-\s/.test(l)) || lines[1] || '';
      const splitParts = compLocLine.split(/\u00a0?—|\s+-\s+/);
      const company = (splitParts[0] || '').replace(/\u00a0/g, ' ').trim();
      const location = (splitParts.slice(1).join(' - ') || 'Remote').replace(/\u00a0/g, ' ').trim();
      if (!company) continue;
      const salLine = lines.find((l) => /\$\d/.test(l)) || '';
      const posted = lines.find((l) => /^\d+[hdwm]$/i.test(l) || /ago$/i.test(l)) || '';
      results.push({
        title,
        company,
        location,
        salary: salLine,
        posted_at: posted,
        snippet: lines.filter((l) => l !== title && l !== compLocLine).join(' · ').slice(0, 700),
        url,
      });
      if (results.length >= 25) break;
    }
    return { mode: 'dom', items: results };
  });

  return (raw.items || []).map((item) => ({
    board: 'simplyhired',
    board_label: 'SimplyHired',
    require_direct_ats: false,
    company: item.company,
    company_domain: '',
    title: item.title,
    location: item.location || 'Remote',
    salary: normalizeSalaryK(item.salary) || item.salary || '',
    posted_at: item.posted_at || '',
    snippet: item.snippet || '',
    url: item.url,
  }));
}

const BOARD_SPECS = {
  ladders: {
    buildUrl: (q) =>
      `https://www.theladders.com/jobs/searchresults-jobs?keywords=${encodeURIComponent(q)}&remoteFlags=Remote&daysPublished=14`,
    extract: extractLadders,
  },
  hiringcafe: {
    buildUrl: (q) =>
      `https://hiringcafe.com/classic?searchState=${encodeURIComponent(JSON.stringify({ searchQuery: q, workplaceTypes: ['Remote'] }))}`,
    extract: extractHiringCafe,
  },
  ziprecruiter: {
    buildUrl: (q) =>
      `https://www.ziprecruiter.com/jobs-search?search=${encodeURIComponent(q)}&location=Remote`,
    extract: extractZipRecruiter,
  },
  builtin: {
    buildUrl: (q) =>
      `https://builtin.com/jobs/remote?search=${encodeURIComponent(q)}`,
    extract: extractBuiltIn,
  },
  simplyhired: {
    buildUrl: (q) =>
      `https://www.simplyhired.com/search?q=${encodeURIComponent(q)}&l=Remote`,
    extract: extractSimplyHired,
  },
};

async function scanSingleBoard(context, boardName, queries, maxPerBoard, deadlineAt) {
  const spec = BOARD_SPECS[boardName];
  if (!spec) {
    return { stats: { status: 'unknown_board', count: 0 }, jobs: [] };
  }

  const page = await context.newPage();
  const collected = [];
  const seen = new Set();
  const stat = { status: 'ok', queries_run: 0, count: 0 };
  const perQueryCap = Math.max(4, Math.ceil(maxPerBoard / Math.max(1, queries.length)));

  try {
    for (let qi = 0; qi < queries.length; qi += 1) {
      if (Date.now() > deadlineAt - 2500 || collected.length >= maxPerBoard) break;
      const q = queries[qi];
      if (qi > 0) await page.waitForTimeout(400);

      const url = spec.buildUrl(q);
      const remaining = Math.max(4000, Math.min(12000, deadlineAt - Date.now() - 1000));
      let resp = null;
      try {
        resp = await page.goto(url, { waitUntil: 'domcontentloaded', timeout: remaining });
      } catch (navErr) {
        if (qi === 0 && collected.length === 0) {
          stat.status = 'timeout';
          stat.error = String(navErr && navErr.message ? navErr.message : navErr).slice(0, 120);
        }
        continue;
      }
      stat.queries_run += 1;

      const gate = await detectPageGate(page, resp);
      if (gate) {
        stat.status = 'gated_skipped';
        stat.reason = gate;
        break; // Ethical stop: never solve, wait out, or bypass challenges.
      }

      const items = await spec.extract(page);
      let addedThisQuery = 0;
      for (const item of items) {
        const key = `${(item.company || '').toLowerCase()}::${(item.title || '').toLowerCase()}`;
        if (!item.title || seen.has(key)) continue;
        seen.add(key);
        collected.push(item);
        addedThisQuery += 1;
        if (addedThisQuery >= perQueryCap || collected.length >= maxPerBoard) break;
      }
    }
  } catch (err) {
    if (collected.length === 0 && stat.status === 'ok') {
      stat.status = 'error';
      stat.error = String(err && err.message ? err.message : err).slice(0, 120);
    }
  } finally {
    try {
      await page.close();
    } catch (_) {}
  }

  stat.count = collected.length;
  return { stats: stat, jobs: collected };
}

function isSafePublicCareersUrl(rawUrl) {
  try {
    const parsed = new URL(String(rawUrl || '').trim());
    if (parsed.protocol !== 'http:' && parsed.protocol !== 'https:') return false;
    const host = (parsed.hostname || '').toLowerCase();
    if (!host || !host.includes('.')) return false;
    if (host === 'localhost' || host === 'localhost.localdomain' || host.endsWith('.local') || host.endsWith('.internal') || host.endsWith('.localhost')) {
      return false;
    }
    if (/^(?:127\.|10\.|192\.168\.|169\.254\.|0\.)/.test(host)) return false;
    if (/^172\.(?:1[6-9]|2\d|3[01])\./.test(host)) return false;
    if (host === '::1' || host.startsWith('fc') || host.startsWith('fd') || host.startsWith('fe80:')) return false;
    return true;
  } catch (_) {
    return false;
  }
}

async function scanCareersUrl(context, rawUrl, deadlineAt) {
  if (!isSafePublicCareersUrl(rawUrl)) {
    return { ok: false, error: 'blocked_or_invalid_url', final_url: '', embedded_ats_urls: [], jobs: [] };
  }
  const page = await context.newPage();
  const out = { ok: true, gated_skipped: false, final_url: rawUrl, embedded_ats_urls: [], jobs: [] };
  try {
    const remaining = Math.max(4000, Math.min(11000, deadlineAt - Date.now() - 800));
    const resp = await page.goto(rawUrl, { waitUntil: 'domcontentloaded', timeout: remaining });
    await Promise.race([
      page.waitForLoadState('networkidle', { timeout: 2200 }).catch(() => {}),
      page.waitForTimeout(1600),
    ]);
    out.final_url = page.url() || rawUrl;
    const gate = await detectPageGate(page, resp);
    if (gate) {
      out.gated_skipped = true;
      out.gate_reason = gate;
      return out;
    }

    const extracted = await page.evaluate(() => {
      const atsRe = /(?:myworkdayjobs\.com|(?:job-)?boards(?:\.eu)?\.greenhouse\.io|jobs\.ashbyhq\.com|jobs(?:\.eu)?\.lever\.co|apply\.workable\.com|ats\.rippling\.com|(?:jobs|careers)\.smartrecruiters\.com|\.bamboohr\.com\/(?:careers|jobs)|recruiting\.paylocity\.com\/recruiting\/jobs\/All\/)/i;
      const roleWordRe = /\b(?:engineer|developer|manager|director|lead|architect|analyst|specialist|coordinator|strategist|consultant|advisor|qa|quality|sre|devops|reliability|implementation|integrations?|solutions|onboarding|product\s+(?:manager|owner|designer|engineer|director|lead|specialist|analyst)|designer|administrator|technician|support|operations|scientist|recruiter|counsel|accountant|marketing|sales)\b/i;
      const boilerplateRe = /^(?:careers?|jobs?|open\s+(?:roles|positions)|openings?|all\s+openings?|current\s+openings?|view\s+openings?|view\s+open\s+positions?|view\s+all(?:\s+jobs|\s+openings|\s+positions)?|see\s+(?:careers?|jobs?|openings?|all\s+openings?)|search\s+jobs?|explore\s+(?:careers?|jobs?|roles?|opportunities)|join\s+(?:us|our\s+team)|apply(?:\s+here|\s+now)?|work\s+with\s+us|about(?:\s+us)?|contact(?:\s+us)?|home|login|log\s+in|sign\s+in|privacy(?:\s+policy)?|terms(?:\s+of\s+use)?|cookie(?:\s+policy)?|faq|help|support|docs|documentation|blog|news|product\s+updates?|product\s+videos?|our\s+culture|life\s+at\b.*|benefits(?:\s+&\s+perks)?|values|diversity.*|quality\s+policy|community\s+support|donations?|request\s+(?:a\s+)?demo|book\s+(?:a\s+)?demo|get\s+started|(?:\d+\+?\s+)?integrations?|next(?:\s+page)?|previous(?:\s+page)?|prev|\d+)$/i;
      const badHrefRe = /(?:privacy|terms|cookie|gdpr|accessibility|linkedin\.com|twitter\.com|x\.com|facebook\.com|instagram\.com|youtube\.com|tiktok\.com|vimeo\.com|wistia\.com|loom\.com|spotify\.com|play\.google\.com|apps\.apple\.com|mailto:|tel:|javascript:|https?:\/\/(?:support|docs|help|homesupport|community|status|staging|learn|training)\.|\/(?:product-updates?|products?|features?|integrations?|solutions?|who-we-serve|donations?|community[-_]support|policy|privacy-policy|support|docs|training|events?|webinars?|case-stud(?:y|ies)|customers?|partners?|blog|news|press|resources?|pricing)(?:\/|[?#]|$)|\/search\/jobs\/in\/|[?&]page=\d+)/i;
      const atsDetailRe = /(?:[?&]gh_jid=\d+|(?:job-)?boards(?:\.eu)?\.greenhouse\.io\/[^/?#]+\/jobs\/\d+|jobs\.ashbyhq\.com\/[^/?#]+\/[0-9a-f-]{8,}|jobs(?:\.eu)?\.lever\.co\/[^/?#]+\/[0-9a-f-]{8,}|apply\.workable\.com\/(?:[^/?#]+\/)?j\/[A-Z0-9]+|ats\.rippling\.com\/[^/?#]+\/jobs\/[0-9a-f-]{8,}|(?:jobs|careers)\.smartrecruiters\.com\/[^/?#]+\/[0-9]+|\.bamboohr\.com\/careers\/\d+|recruiting\.paylocity\.com\/Recruiting\/Jobs\/Details\/[^/?#]+|workforcenow\.adp\.com\/.*\bjobId=|\.myworkdayjobs\.com\/.*\/job\/|teamtailor\.com\/jobs\/\d+|icims\.com\/jobs\/\d+|oraclecloud\.com\/.*\/job\/\d+|[?&](?:jobId|requisitionId|opportunityId)=[^&#]+)/i;
      const sameSitePathRe = /^\/(?:jobs?|careers?|positions?|openings?)\/([^/?#]{2,})(?:\/([^/?#]{2,}))?(?:\/([^/?#]{2,}))?\/?$/i;
      const subpageSlugs = new Set([
        'about', 'all', 'benefits', 'benefits-and-perks', 'browse', 'campus', 'category',
        'categories', 'culture', 'deib', 'department', 'departments', 'diversity',
        'early-careers', 'faq', 'filter', 'in', 'inclusion', 'index', 'internships',
        'internships-program', 'life', 'location', 'locations', 'openings', 'opportunities',
        'our-story', 'our-team', 'overview', 'page', 'positions', 'search', 'students',
        'tag', 'tags', 'team', 'teams', 'values', 'veterans', 'why-us',
      ]);

      const cleanTitle = (raw) => {
        let t = String(raw || '').replace(/[\uE000-\uF8FF\uFFFD]/g, ' ').replace(/[→➔➜➝➞▶▸►›»↗←↑↓]/g, ' ').replace(/\s+/g, ' ').trim();
        while (t) {
          let next = t.replace(/(?:\s*[-–—|·•:,]\s*|\s+)(?:apply(?:\s+(?:now|here|today))?|learn\s+more|read\s+more|view\s+(?:job|role|posting|details)|see\s+details)\s*[!.]*$/i, '').trim();
          if (next === t) {
            const nextNew = t.replace(/(?:\s*[-–—|·•:,]\s*|\s+)new!?$/i, '').trim();
            if (nextNew !== t && nextNew.split(/\s+/).length >= 2) next = nextNew;
          }
          if (next === t) break;
          t = next;
        }
        return t.replace(/[\s\-–—|·•:,]+$/, '').trim();
      };

      const isValidJobHref = (href, txt) => {
        if (!href || badHrefRe.test(href)) return false;
        if (atsDetailRe.test(href)) return true;
        try {
          const parsed = new URL(href, document.location.href);
          if (!/^https?:$/i.test(parsed.protocol)) return false;
          const m = sameSitePathRe.exec(parsed.pathname || '');
          if (!m) return false;
          const segs = [m[1], m[2], m[3]].filter(Boolean).map((s) => s.toLowerCase().replace(/\/+$/, ''));
          if (!segs.length || segs.some((s) => subpageSlugs.has(s))) return false;
          const hasId = /\d{4,}|[0-9a-f]{8}-[0-9a-f]{4}/i.test(parsed.pathname);
          const pathWords = parsed.pathname.replace(/[-_]+/g, ' ');
          const hasRole = roleWordRe.test(txt) || roleWordRe.test(pathWords);
          return hasId || (hasRole && txt.split(/\s+/).length >= 2);
        } catch (_) {
          return false;
        }
      };

      const embAts = [];
      const seenAts = new Set();
      for (const el of document.querySelectorAll('a[href], iframe[src]')) {
        const u = (el.href || el.src || '').trim();
        if (u && atsRe.test(u) && !seenAts.has(u)) {
          seenAts.add(u);
          embAts.push(u);
        }
      }

      const jobs = [];
      const seenJobs = new Set();
      const pushJob = (title, url, locationStr, snippet) => {
        const cleanT = cleanTitle(title);
        if (!cleanT || cleanT.length < 4 || cleanT.length > 130 || boilerplateRe.test(cleanT)) return;
        const cleanUrl = String(url || document.location.href || '').trim();
        if (badHrefRe.test(cleanUrl)) return;
        const k = cleanT.toLowerCase() + '::' + cleanUrl.toLowerCase();
        if (seenJobs.has(k)) return;
        seenJobs.add(k);
        jobs.push({
          title: cleanT,
          url: cleanUrl,
          location: String(locationStr || '').replace(/\s+/g, ' ').trim(),
          snippet: String(snippet || '').replace(/\s+/g, ' ').trim().slice(0, 900),
        });
      };

      for (const sc of document.querySelectorAll('script[type="application/ld+json"]')) {
        try {
          const parsed = JSON.parse(sc.textContent || '');
          const queue = Array.isArray(parsed) ? [...parsed] : [parsed];
          while (queue.length) {
            const n = queue.shift();
            if (!n || typeof n !== 'object') continue;
            if (Array.isArray(n['@graph'])) queue.push(...n['@graph']);
            const tVal = Array.isArray(n['@type']) ? n['@type'].join(' ') : String(n['@type'] || '');
            if (/JobPosting/i.test(tVal)) {
              const title = n.title || n.name || '';
              const loc = String(n.jobLocationType || '').toUpperCase() === 'TELECOMMUTE' ? 'Remote' : '';
              pushJob(title, n.url || n.sameAs || document.location.href, loc, (n.description || '').replace(/<[^>]+>/g, ' '));
            }
          }
        } catch (_) {}
      }

      for (const a of document.querySelectorAll('a[href]')) {
        if (jobs.length >= 40) break;
        if (a.closest('header, nav, footer, aside, [role="navigation"], [role="banner"], [role="contentinfo"]')) continue;
        const href = (a.href || '').trim();
        if (!href || badHrefRe.test(href)) continue;
        const rawLines = (a.innerText || a.textContent || '').split('\n').map((s) => s.replace(/\s+/g, ' ').trim()).filter(Boolean);
        if (!rawLines.length) continue;
        const candidateLine = (/^new$/i.test(rawLines[0]) && rawLines[1]) ? rawLines[1] : rawLines[0];
        const txt = cleanTitle(candidateLine);
        if (!txt || txt.length < 4 || txt.length > 100 || boilerplateRe.test(txt)) continue;
        const wc = txt.split(/\s+/).length;
        if (wc > 14) continue;
        if (!isValidJobHref(href, txt)) continue;
        let locHint = '';
        let snipHint = '';
        const card = a.closest('li, tr, article, [class*="job"], [class*="position"], [class*="career"], [class*="opening"], div');
        if (card) {
          const lines = (card.innerText || '').split('\n').map((s) => s.trim()).filter(Boolean);
          locHint = lines.find((l) => l !== candidateLine && l !== txt && (/\bremote\b|hybrid|on-?site|\bUSA\b|\bUS\b|,\s*[A-Z]{2}\b/i.test(l))) || '';
          snipHint = lines.filter((l) => l !== candidateLine && l !== txt).slice(0, 6).join(' · ');
        }
        pushJob(txt, href, locHint, snipHint);
      }

      return { embAts, jobs };
    });

    out.embedded_ats_urls = extracted.embAts || [];
    out.jobs = extracted.jobs || [];
  } catch (err) {
    out.ok = false;
    out.error = String(err && err.message ? err.message : err).slice(0, 140);
  } finally {
    try {
      await page.close();
    } catch (_) {}
  }
  return out;
}

async function main() {
  const startedAt = Date.now();
  const opts = parseArgs(process.argv.slice(2));
  const pw = loadPlaywright();
  if (!pw || !pw.chromium) {
    process.stdout.write(
      JSON.stringify({ ok: false, reason: 'playwright_not_installed', boards: {}, jobs: [] }) + '\n'
    );
    return;
  }

  const hasLocalChrome =
    process.platform === 'darwin' &&
    fs.existsSync('/Applications/Google Chrome.app/Contents/MacOS/Google Chrome');

  let browser = null;
  const boardStats = {};
  const allJobs = [];
  const globalSeen = new Set();

  try {
    browser = await pw.chromium.launch({
      headless: true,
      ...(hasLocalChrome ? { channel: 'chrome' } : {}),
    });
    const context = await browser.newContext({
      userAgent: USER_AGENT,
      viewport: { width: 1280, height: 900 },
    });
    await context.route('**/*', (route) => {
      const rtype = route.request().resourceType();
      if (rtype === 'image' || rtype === 'media' || rtype === 'font') {
        return route.abort();
      }
      return route.continue();
    });

    const deadlineAt = startedAt + opts.deadlineMs;
    if (Array.isArray(opts.careersUrls) && opts.careersUrls.length > 0) {
      const targetUrls = opts.careersUrls.slice(0, 6);
      const careerTasks = targetUrls.map((u) =>
        scanCareersUrl(context, u, deadlineAt).then((res) => ({ url: u, res }))
      );
      let cTimer = null;
      const cResults = await Promise.race([
        Promise.all(careerTasks),
        new Promise((resolve) => {
          cTimer = setTimeout(() => resolve([]), Math.max(3000, opts.deadlineMs));
          if (typeof cTimer.unref === 'function') cTimer.unref();
        }),
      ]);
      if (cTimer) clearTimeout(cTimer);
      const resultsMap = {};
      for (const entry of cResults) {
        resultsMap[entry.url] = entry.res;
      }
      process.stdout.write(
        JSON.stringify({
          ok: true,
          mode: 'careers',
          duration_sec: Number(((Date.now() - startedAt) / 1000).toFixed(2)),
          results: resultsMap,
        }) + '\n'
      );
      return;
    }

    const tasks = opts.boards.map((b) =>
      scanSingleBoard(context, b, opts.queries, opts.maxPerBoard, deadlineAt).then((res) => ({
        board: b,
        res,
      }))
    );

    let deadlineTimer = null;
    const results = await Promise.race([
      Promise.all(tasks),
      new Promise((resolve) => {
        deadlineTimer = setTimeout(() => resolve([]), Math.max(3000, opts.deadlineMs));
        if (typeof deadlineTimer.unref === 'function') deadlineTimer.unref();
      }),
    ]);
    if (deadlineTimer) clearTimeout(deadlineTimer);

    for (const entry of results) {
      boardStats[entry.board] = entry.res.stats;
      for (const job of entry.res.jobs) {
        const gKey = `${job.board}::${(job.company || '').toLowerCase()}::${(job.title || '').toLowerCase()}`;
        if (globalSeen.has(gKey)) continue;
        globalSeen.add(gKey);
        allJobs.push(job);
      }
    }

    process.stdout.write(
      JSON.stringify({
        ok: true,
        duration_sec: Number(((Date.now() - startedAt) / 1000).toFixed(2)),
        queries: opts.queries,
        boards: boardStats,
        jobs: allJobs,
      }) + '\n'
    );
  } catch (err) {
    process.stdout.write(
      JSON.stringify({
        ok: false,
        reason: 'browser_launch_failed',
        error: String(err && err.message ? err.message : err).slice(0, 180),
        duration_sec: Number(((Date.now() - startedAt) / 1000).toFixed(2)),
        boards: boardStats,
        jobs: allJobs,
      }) + '\n'
    );
  } finally {
    if (browser) {
      let closeTimer = null;
      await Promise.race([
        browser.close().catch(() => {}),
        new Promise((resolve) => {
          closeTimer = setTimeout(resolve, 2500);
          if (typeof closeTimer.unref === 'function') closeTimer.unref();
        }),
      ]);
      if (closeTimer) clearTimeout(closeTimer);
    }
  }
}

main()
  .then(() => process.exit(0))
  .catch((err) => {
  process.stdout.write(
    JSON.stringify({
      ok: false,
      reason: 'fatal',
      error: String(err && err.message ? err.message : err).slice(0, 180),
      boards: {},
      jobs: [],
    }) + '\n'
  );
  process.exit(0);
});
