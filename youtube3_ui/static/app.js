'use strict';

(() => {
  const $ = (selector, root = document) => root.querySelector(selector);
  const $$ = (selector, root = document) => Array.from(root.querySelectorAll(selector));
  const token = $('meta[name="csrf-token"]').content;

  const store = {
    get(key, fallback) {
      try {
        const saved = localStorage.getItem(`youtube3-ui.${key}`);
        return saved === null ? fallback : JSON.parse(saved);
      } catch {
        return fallback;
      }
    },
    set(key, value) {
      try {
        localStorage.setItem(`youtube3-ui.${key}`, JSON.stringify(value));
      } catch {
        // A full or disabled store: the choice lasts for this page only.
      }
    },
  };

  const state = {
    status: null,
    jobs: new Map(),
    profile: store.get('profile', ''),
    folder: store.get('folder', ''),
    parent: '',
    mode: 'video',
    subtitleSource: 'video',
    accessMode: 'none',
    polling: false,
    urgent: false,
    filesTicket: 0,
  };

  // Helpers

  function el(tag, props, ...children) {
    const node = document.createElement(tag);
    for (const [key, value] of Object.entries(props || {})) {
      if (key === 'class') node.className = value;
      else if (key === 'dataset') Object.assign(node.dataset, value);
      else if (key.startsWith('on')) node.addEventListener(key.slice(2), value);
      else if (key in node) node[key] = value;
      else node.setAttribute(key, value);
    }
    node.append(...children.filter((child) => child !== null && child !== undefined && child !== false));
    return node;
  }

  function table(headers, rows, wrap = []) {
    const body = el('tbody');
    for (const cells of rows) {
      body.append(el('tr', {}, ...cells.map((cell, index) => el('td', { class: wrap.includes(index) ? 'wrap' : '' }, cell ?? ''))));
    }
    const head = el('thead', {}, el('tr', {}, ...headers.map((header) => el('th', {}, header))));
    return el('div', { class: 'table-wrap' }, el('table', {}, head, body));
  }

  const URL_PATTERN = /\bhttps?:\/\/[^\s<>"']+/g;

  function linkify(line) {
    const fragment = document.createDocumentFragment();
    let last = 0;
    for (const match of line.matchAll(URL_PATTERN)) {
      fragment.append(line.slice(last, match.index));
      fragment.append(el('a', { href: match[0], target: '_blank', rel: 'noopener noreferrer' }, match[0]));
      last = match.index + match[0].length;
    }
    fragment.append(line.slice(last));
    return fragment;
  }

  function formatSize(bytes) {
    const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB'];
    let size = bytes;
    let unit = 0;
    while (size >= 1024 && unit < units.length - 1) {
      size /= 1024;
      unit += 1;
    }
    return `${unit ? size.toFixed(1) : size} ${units[unit]}`;
  }

  function formatTime(seconds) {
    return new Date(seconds * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', second: '2-digit' });
  }

  async function request(path, options) {
    const response = await fetch(path, options);
    const data = await response.json().catch(() => ({}));
    if (!response.ok) throw new Error(data.error || `${response.status} ${response.statusText}`);
    return data;
  }

  const get = (path) => request(path);
  const post = (path, body) => request(path, {
    method: 'POST',
    headers: { 'Content-Type': 'application/json', 'X-CSRF-Token': token },
    body: JSON.stringify(body),
  });

  let noticeTimer;

  function notify(message, kind = 'error') {
    const notice = $('#notice');
    notice.textContent = message;
    notice.className = `notice ${kind}`;
    notice.hidden = false;
    clearTimeout(noticeTimer);
    noticeTimer = setTimeout(() => { notice.hidden = true; }, 8000);
  }

  function need(value, message) {
    if (String(value || '').trim()) return true;
    notify(message);
    return false;
  }

  const secretsPath = () => state.status?.secrets.path ?? '';

  // Tabs

  function showTab(name) {
    $('#notice').hidden = true;
    for (const tab of $$('.tabs [role="tab"]')) {
      tab.setAttribute('aria-selected', String(tab.dataset.tab === name));
    }
    for (const pane of $$('.pane')) pane.hidden = pane.id !== `tab-${name}`;
    if (name === 'files') loadFiles(state.folder);
  }

  for (const tab of $$('.tabs [role="tab"]')) {
    tab.addEventListener('click', () => showTab(tab.dataset.tab));
  }

  // Download form

  const form = $('#download-form');
  const fields = form.elements;

  function visible(when) {
    return when.split(' ').some((condition) => {
      if (condition === 'all') return true;
      const [first, second] = condition.split(':');
      if (first === 'access') return state.accessMode === second;
      return state.mode === first && (second === undefined || state.subtitleSource === second);
    });
  }

  function updateForm() {
    state.mode = fields.mode.value;
    state.subtitleSource = fields.source.value;
    state.accessMode = fields.access_mode.value;
    for (const node of $$('[data-when]', form)) node.hidden = !visible(node.dataset.when);
    $('#go').textContent = {
      video: 'Download',
      playlist: 'Preview selection',
      subtitles: 'Preview selection',
      formats: 'List formats',
    }[state.mode];
    // The library refuses a height limit together with audio-only or an exact format.
    fields.quality.disabled = fields.audio_only.checked || fields.format_id.value.trim() !== '';
  }

  function downloadOptions(values) {
    const browser = state.accessMode === 'browser';
    return {
      media: {
        audio_only: values.audio_only === 'on',
        audio_format: values.audio_only === 'on' ? values.audio_format : '',
        format_id: values.format_id,
        subtitles: values.subtitles,
        auto_subtitles: values.auto_subtitles === 'on',
        write_metadata: values.write_metadata === 'on',
        write_thumbnail: values.write_thumbnail === 'on',
      },
      transfer: {
        limit_rate: values.limit_rate,
        retries: values.retries,
        fragment_retries: values.fragment_retries,
        sleep_interval: values.sleep_interval,
      },
      access: {
        cookies: state.accessMode === 'file' ? values.cookies : '',
        browser: browser ? values.browser : '',
        browser_profile: browser ? values.browser_profile : '',
      },
    };
  }

  form.addEventListener('change', updateForm);
  fields.format_id.addEventListener('input', updateForm);

  form.addEventListener('submit', (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(form));
    const options = downloadOptions(values);
    const output = state.folder;
    if (state.mode === 'video') {
      if (!need(values.video, 'Enter a video URL or ID.')) return;
      startJob('download_video', {
        video: values.video.trim(),
        output,
        quality: values.quality ?? '',
        dry_run: event.submitter === $('#preview'),
        ...options,
      });
    } else if (state.mode === 'playlist') {
      if (!need(values.playlist, 'Enter a playlist URL or ID.')) return;
      startJob('preview_playlist', {
        playlist: values.playlist.trim(),
        output,
        start: values.start,
        end: values.end,
        quality: values.quality ?? '',
        ...options,
      });
    } else if (state.mode === 'subtitles') {
      const source = values.source;
      if (!need(values.languages, 'Enter at least one subtitle language, such as en or de.')) return;
      if (source === 'video' && !need(values.video, 'Enter a video URL or ID.')) return;
      if (source === 'export' && !need(values.export, 'Enter the path of a likes export file.')) return;
      if (source === 'channel' && !need(values.channel, 'Enter a channel ID or @handle.')) return;
      startJob('preview_subtitles', {
        output,
        languages: values.languages.trim(),
        source,
        video: source === 'video' ? values.video.trim() : '',
        profile: state.profile,
        secrets: secretsPath(),
        export: source === 'export' ? values.export.trim() : '',
        channel: source === 'channel' ? values.channel.trim() : '',
        after: values.after ?? '',
        before: values.before ?? '',
        only_channel: values.only_channel ?? '',
        auto_subtitles: values.auto_captions === 'on',
        transfer: options.transfer,
        access: options.access,
      });
    } else {
      if (!need(values.video, 'Enter a video URL or ID.')) return;
      startJob('formats', { video: values.video.trim(), access: options.access });
    }
  });

  function useFormat(formatId) {
    fields.format_id.value = formatId;
    fields.mode.value = 'video';
    $('details.options', form).open = true;
    updateForm();
    showTab('download');
    form.scrollIntoView({ block: 'start' });
    notify(`Format ${formatId} selected.`, 'info');
  }

  // Library and account actions

  function accountJob(action, params = {}) {
    if (!state.profile) {
      notify('Choose a channel profile first: log in on the Account tab.');
      return;
    }
    startJob(action, { profile: state.profile, secrets: secretsPath(), ...params });
  }

  $('#export-likes').addEventListener('click', () => accountJob('export_likes', { folder: state.folder }));
  $('#channel-videos').addEventListener('click', () => accountJob('channel_videos', { folder: state.folder }));
  $('#subscriptions').addEventListener('click', () => accountJob('subscriptions'));

  $('#playlist-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const playlist = new FormData(event.target).get('playlist').trim();
    if (need(playlist, 'Enter a playlist ID.')) accountJob('playlist_items', { playlist });
  });

  $('#verify-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const values = Object.fromEntries(new FormData(event.target));
    const video = values.video.trim();
    if (need(video, 'Enter a video ID.')) {
      accountJob('verify_video', { video, country: values.country.trim().toUpperCase() });
    }
  });

  $('#login-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const profile = new FormData(event.target).get('profile').trim();
    if (need(profile, 'Enter a profile name.')) startJob('login', { profile, secrets: secretsPath() });
  });

  $('#secrets-form').addEventListener('submit', (event) => {
    event.preventDefault();
    const source = new FormData(event.target).get('source').trim();
    if (!need(source, 'Enter the path of the client secrets file.')) return;
    const installed = state.status?.secrets.installed;
    if (installed && !confirm(`Replace the client secrets at ${secretsPath()}?`)) return;
    startJob('install_secrets', { source, secrets: secretsPath(), overwrite: Boolean(installed) });
  });

  $('#profile').addEventListener('change', (event) => {
    state.profile = event.target.value;
    store.set('profile', state.profile);
  });

  function renderStatus() {
    const status = state.status;
    const select = $('#profile');
    select.replaceChildren();
    if (!status.profiles.length) select.append(el('option', { value: '' }, 'No profile yet'));
    for (const profile of status.profiles) {
      const channel = profile.id ? profile.title : profile.problem;
      select.append(el('option', { value: profile.name }, `${profile.name} — ${channel}`));
    }
    if (!status.profiles.some((profile) => profile.name === state.profile)) {
      state.profile = status.profiles[0]?.name ?? '';
    }
    select.value = state.profile;
    store.set('profile', state.profile);

    const rows = status.profiles.map((profile) => [
      profile.name,
      profile.id ? `${profile.title} (${profile.id})` : profile.problem,
      el('span', { class: 'actions' },
        el('button', { type: 'button', class: 'link', onclick: () => startJob('whoami', { profile: profile.name, secrets: secretsPath() }) }, 'Check'),
        ' ',
        el('button', { type: 'button', class: 'link', onclick: () => startJob('login', { profile: profile.name, secrets: secretsPath() }) }, 'Log in again')),
    ]);
    const box = $('#profiles');
    box.replaceChildren();
    if (rows.length) {
      box.append(table(['Profile', 'Channel', ''], rows));
    } else {
      box.append(el('p', { class: 'hint' }, 'No profile yet. Log in below to create one.'));
    }

    const { tools, secrets } = status;
    const requirements = [
      ['Client secrets', secrets.installed, 'Install them above to use likes, channel and playlist features.'],
      ['yt-dlp', tools.yt_dlp, 'Downloads need it: pip install "youtube3[download]".'],
      ['FFmpeg', tools.ffmpeg && tools.ffprobe, 'Needed to merge video and audio and to convert audio.'],
      ['JavaScript runtime', Boolean(tools.js_runtime), 'YouTube extraction works best with Deno or Node on the PATH.'],
    ];
    $('#tools').replaceChildren(...requirements.map(([name, ok]) => el('li', { class: ok ? 'ok' : 'missing' }, name)));
    $('#requirements').replaceChildren(...requirements.map(([name, ok, hint]) => el(
      'li', { class: ok ? 'ok' : 'missing' }, ok ? `${name}: available` : `${name}: missing. ${hint}`)));
    $('#secrets-status').textContent = secrets.installed
      ? `Installed at ${secrets.path}.`
      : `Not installed. Expected at ${secrets.path}.`;
  }

  async function loadStatus() {
    try {
      state.status = await get('/api/status');
      if (!state.folder) setFolder(state.status.default_folder);
      renderStatus();
    } catch (error) {
      notify(error.message);
    }
  }

  // Files

  function setFolder(path) {
    state.folder = path;
    store.set('folder', path);
    $('#folder').value = path;
    $('#files-path').value = path;
    $('#saves-to').textContent = `Saves to ${path}`;
  }

  function renderFiles(listing) {
    const box = $('#files');
    box.replaceChildren();
    if (listing.missing) {
      box.append(el('p', { class: 'hint' }, 'This folder does not exist yet.'));
      box.append(el('button', { type: 'button', onclick: () => loadFiles(listing.path, true) }, 'Create this folder'));
      return;
    }
    if (!listing.entries.length) {
      box.append(el('p', { class: 'hint' }, 'This folder is empty.'));
      return;
    }
    const rows = listing.entries.map((entry) => [
      entry.directory
        ? el('button', {
          type: 'button',
          class: 'link',
          onclick: () => loadFiles(`${listing.path.replace(/\/+$/, '')}/${entry.name}`),
        }, `${entry.name}/`)
        : entry.name,
      entry.directory ? '' : formatSize(entry.size),
      formatTime(entry.modified),
    ]);
    box.append(table(['Name', 'Size', 'Modified'], rows, [0]));
    if (listing.total > listing.entries.length) {
      box.append(el('p', { class: 'hint' }, `Showing the first ${listing.entries.length} of ${listing.total}.`));
    }
  }

  async function loadFiles(path, create = false) {
    const box = $('#files');
    const ticket = ++state.filesTicket;
    try {
      const listing = await post(create ? '/api/fs/mkdir' : '/api/fs/list', { path });
      if (ticket !== state.filesTicket) return;  // a newer request is on its way
      state.parent = listing.parent;
      setFolder(listing.path);
      renderFiles(listing);
    } catch (error) {
      if (ticket === state.filesTicket) box.replaceChildren(el('p', { class: 'hint' }, error.message));
    }
  }

  $('#browse').addEventListener('click', () => showTab('files'));
  $('#folder').addEventListener('change', (event) => {
    const path = event.target.value.trim();
    if (!path) return;
    setFolder(path);
    if (!$('#tab-files').hidden) loadFiles(path);
  });
  $('#files-path').addEventListener('keydown', (event) => {
    if (event.key === 'Enter') {
      event.preventDefault();
      loadFiles(event.target.value.trim());
    }
  });
  $('#files-go').addEventListener('click', () => loadFiles($('#files-path').value.trim()));
  $('#files-up').addEventListener('click', () => loadFiles(state.parent));
  $('#files-refresh').addEventListener('click', () => loadFiles(state.folder));

  // Jobs

  const STATUS = { queued: 'Queued', running: 'Running', done: 'Done', failed: 'Failed', cancelled: 'Stopped' };
  const isActive = (job) => job.status === 'queued' || job.status === 'running';

  async function startJob(action, params) {
    state.urgent = true;
    try {
      await post('/api/jobs', { action, params });
      await refreshJobs();
      return true;
    } catch (error) {
      notify(error.message);
      return false;
    }
  }

  async function cancelJob(id) {
    try {
      await post(`/api/jobs/${id}/cancel`, {});
      await refreshJobs();
    } catch (error) {
      notify(error.message);
    }
  }

  function createCard(job) {
    const card = el('article', { class: 'job', dataset: { id: job.id } },
      el('header', {}, el('span', { class: 'badge' }), el('h3', {}, job.title), el('span', { class: 'when' })),
      el('div', { class: 'bar', hidden: true }, el('div', { class: 'fill' })),
      el('p', { class: 'detail' }),
      el('div', { class: 'result' }),
      el('div', { class: 'controls' },
        el('button', { type: 'button', onclick: () => cancelJob(job.id) }, 'Stop'),
        el('button', {
          type: 'button',
          onclick: () => { card.dataset.log = card.dataset.log === 'open' ? 'closed' : 'open'; },
        }, 'Show log')),
      el('div', { class: 'log', hidden: true }));
    $('#jobs').prepend(card);
    return card;
  }

  function appendLog(card, lines) {
    const log = $('.log', card);
    const stick = log.scrollTop + log.clientHeight >= log.scrollHeight - 24;
    for (const line of lines) log.append(el('div', {}, linkify(line)));
    while (log.childElementCount > 600) log.firstElementChild.remove();
    if (stick) log.scrollTop = log.scrollHeight;
  }

  function updateCard(card, job) {
    card.dataset.status = job.status;
    $('.badge', card).textContent = STATUS[job.status] || job.status;
    $('.when', card).textContent = formatTime(job.finished || job.started || job.created);
    const active = isActive(job);
    const [stop, toggle] = $$('.controls button', card);
    stop.hidden = !active;
    const bar = $('.bar', card);
    bar.hidden = !active;
    bar.classList.toggle('indeterminate', active && job.percent === null);
    $('.fill', bar).style.width = job.percent === null ? '' : `${job.percent}%`;
    const parts = [];
    if (active && job.total) parts.push(`${Math.min(job.step, job.total)} of ${job.total}`);
    if (active && job.detail) parts.push(job.detail);
    $('.detail', card).textContent = parts.join(' · ');
    const log = $('.log', card);
    const hasLog = log.childElementCount > 0;
    const open = hasLog && (card.dataset.log === 'open' || (card.dataset.log !== 'closed' && (active || job.status === 'failed')));
    log.hidden = !open;
    toggle.hidden = !hasLog;
    toggle.textContent = open ? 'Hide log' : `Show log (${job.lines + job.dropped})`;
    $('#no-jobs').hidden = state.jobs.size > 0;
  }

  function renderTable(spec, job) {
    const rows = spec.rows.map((row) => spec.columns.map((column) => row[column.key]));
    const wrap = spec.columns.flatMap((column, index) => (column.wrap ? [index] : []));
    const wrapTable = table(spec.columns.map((column) => column.label), rows, wrap);
    if (spec.total > spec.rows.length) {
      wrapTable.append(el('p', { class: 'hint' }, `Showing the first ${spec.rows.length} of ${spec.total}.`));
    }
    if (job.action === 'formats') makeSelectable(wrapTable, spec.rows);
    return wrapTable;
  }

  function makeSelectable(wrap, rows) {
    const chosen = [];
    const use = el('button', { type: 'button', disabled: true, onclick: () => useFormat(formatId(chosen)) }, 'Use in the video form');
    const lines = $$('tbody tr', wrap);
    lines.forEach((line, index) => {
      const row = rows[index];
      line.classList.add('selectable');
      line.tabIndex = 0;
      const toggle = () => {
        const at = chosen.indexOf(row);
        if (at >= 0) chosen.splice(at, 1);
        else {
          if (chosen.length === 2) chosen.shift();
          chosen.push(row);
        }
        lines.forEach((other, position) => other.classList.toggle('selected', chosen.includes(rows[position])));
        use.disabled = chosen.length === 0;
      };
      line.addEventListener('click', toggle);
      line.addEventListener('keydown', (event) => {
        if (event.key === 'Enter' || event.key === ' ') {
          event.preventDefault();
          toggle();
        }
      });
    });
    wrap.append(el('div', { class: 'next' },
      el('span', { class: 'hint' }, 'Click one format, or a video-only and an audio-only format to combine them.'), use));
  }

  function formatId(chosen) {
    if (chosen.length < 2) return chosen[0].format_id;
    const [first, second] = chosen;
    // A pair is a video-only format followed by an audio-only one; anything else is the last pick.
    if ((first.vcodec === 'none') === (second.vcodec === 'none')) return second.format_id;
    const video = first.vcodec === 'none' ? second : first;
    const audio = video === first ? second : first;
    return `${video.format_id}+${audio.format_id}`;
  }

  function renderButton(spec) {
    const options = (spec.options || []).map((option) => {
      const input = el('input', { type: 'checkbox', id: `option-${spec.action}-${option.name}`, checked: option.default });
      return { name: option.name, input, node: el('label', { class: 'check', htmlFor: input.id }, input, ` ${option.label}`) };
    });
    const go = el('button', {
      type: 'button',
      class: 'primary',
      onclick: () => {
        go.disabled = true;
        const extra = Object.fromEntries(options.map(({ name, input }) => [name, input.checked]));
        startJob(spec.action, { ...spec.params, ...extra }).then((started) => { go.disabled = !started; });
      },
    }, spec.label);
    return el('div', { class: 'next' }, ...options.map((option) => option.node), go);
  }

  function renderOutcome(card, job) {
    const box = $('.result', card);
    box.replaceChildren();
    if (job.error) box.append(el('p', { class: 'error' }, job.error));
    const view = job.result;
    if (!view) return;
    if (view.text) box.append(el('p', {}, view.text));
    if (view.table) box.append(renderTable(view.table, job));
    if (view.page) {
      const link = `/file?path=${encodeURIComponent(view.page)}&token=${encodeURIComponent(token)}`;
      box.append(el('p', {}, el('a', { href: link, target: '_blank', rel: 'noopener' }, 'Open the page')));
    }
    if (view.folder) {
      box.append(el('button', {
        type: 'button',
        class: 'link',
        onclick: () => { setFolder(view.folder); showTab('files'); },
      }, 'Show the folder'));
    }
    for (const spec of view.buttons || []) box.append(renderButton(spec));
  }

  async function syncJob(card, job) {
    const finished = !isActive(job);
    const wantsResult = finished && job.status === 'done' && !job.shown;
    const detail = await get(`/api/jobs/${job.id}?since=${job.offset}${wantsResult ? '&result=1' : ''}`);
    if (detail.log.length) {
      appendLog(card, detail.log);
      job.offset += detail.log.length;
    }
    if (detail.result !== undefined) job.result = detail.result;
    if (finished && !job.shown) {
      job.shown = true;
      renderOutcome(card, job);
      if (job.status === 'done') {
        if (job.action === 'login') state.profile = job.params.profile;
        loadStatus();
        if (!$('#tab-files').hidden) loadFiles(state.folder);
      }
    }
  }

  async function refreshJobs() {
    if (state.polling) return;
    state.polling = true;
    try {
      const { jobs } = await get('/api/jobs');
      const listed = new Set(jobs.map((job) => job.id));
      for (const [id] of state.jobs) {
        if (listed.has(id)) continue;
        state.jobs.delete(id);
        $(`.job[data-id="${id}"]`)?.remove();
      }
      for (const summary of jobs.slice().reverse()) {
        let job = state.jobs.get(summary.id);
        let card = job ? $(`.job[data-id="${job.id}"]`) : null;
        if (!job) {
          job = { ...summary, offset: 0, result: null, shown: false };
          state.jobs.set(job.id, job);
        }
        const changed = summary.revision !== job.revision || summary.status !== job.status;
        Object.assign(job, summary);
        card = card || createCard(job);
        if (changed) await syncJob(card, job);
        updateCard(card, job);
      }
    } catch {
      // The server is stopping or unreachable; the next poll tries again.
    } finally {
      state.polling = false;
    }
  }

  async function poll() {
    await refreshJobs();
    const active = Array.from(state.jobs.values()).some(isActive) || state.urgent;
    state.urgent = false;
    setTimeout(poll, active ? 700 : 4000);
  }

  // Start

  setFolder(state.folder);
  updateForm();
  loadStatus();
  poll();
})();
