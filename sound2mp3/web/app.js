/* Sound2MP3 — інтерфейс: один екран, чотири стани, жодних фреймворків. */
(() => {
  'use strict';

  const DEFAULT_HINT = 'Пряме посилання на аудіофайл, шлях до файлу на диску або трек SoundCloud із дозволеним завантаженням';
  const INVALID_FALLBACK = 'Це не схоже на посилання чи шлях до файлу. Вставте повну адресу (https://…) або повний шлях на кшталт C:\\Музика\\трек.flac';
  const NETWORK_FAIL = 'Не вдалося зв’язатися із застосунком. Спробуйте ще раз.';
  const WORK_DELAY_MS = 300;
  const POLL_FAST_MS = 200;
  const POLL_SLOW_MS = 1500;

  const el = {};
  for (const id of [
    'main', 'view-idle', 'view-working', 'view-done', 'view-error',
    'url', 'field', 'paste-btn', 'url-error', 'url-error-text', 'notice', 'notice-title', 'notice-text',
    'hint', 'submit-btn',
    'work-heading', 'work-track', 'progress', 'progress-fill', 'work-stage', 'cancel-btn',
    'done-heading', 'done-name', 'done-meta', 'done-folder', 'open-folder-btn', 'again-btn',
    'err-title', 'err-message', 'err-details', 'err-details-text', 'retry-btn', 'err-back-btn',
    'folder-display', 'change-folder-btn', 'sc-status', 'sc-action-btn', 'sc-error', 'announcer',
  ]) {
    el[id] = document.getElementById(id);
  }

  const state = {
    initialized: false,
    view: 'idle',
    job: null,
    submittedUrl: '',
    fieldError: '',
    notice: null,
    hint: DEFAULT_HINT,
    awaitingWork: false,
    workTimer: null,
    cancelling: false,
    submitting: false,
    pasting: false,
    selectingFolder: false,
    sc: { state: 'unknown', configured: false, login_pending: false },
    scBusy: false,
    scError: '',
    folderDisplay: '…',
  };

  let epoch = 0;
  let pollTimer = null;
  let pollInFlight = false;
  let pollQueued = false;
  let announceTimer = null;

  // ------------------------------------------------------------------ дрібниці

  const sizeInt = new Intl.NumberFormat('uk-UA', { maximumFractionDigits: 0 });
  const sizeOne = new Intl.NumberFormat('uk-UA', { minimumFractionDigits: 1, maximumFractionDigits: 1 });

  function formatSize(bytes) {
    if (!Number.isFinite(bytes) || bytes <= 0) return '';
    if (bytes < 1024) return `${sizeInt.format(bytes)} Б`;
    if (bytes < 1024 * 1024) return `${sizeInt.format(bytes / 1024)} КБ`;
    return `${sizeOne.format(bytes / (1024 * 1024))} МБ`;
  }

  function setText(node, text) {
    const value = String(text ?? '');
    if (node.textContent !== value) node.textContent = value;
  }

  function focusEl(node) {
    if (!node) return;
    try {
      node.focus({ preventScroll: true });
    } catch (_) {
      node.focus();
    }
  }

  function focusUrl(toEnd = false) {
    if (state.view !== 'idle') return;
    focusEl(el.url);
    if (toEnd) {
      const end = el.url.value.length;
      try {
        el.url.setSelectionRange(end, end);
      } catch (_) { /* деякі типи input не мають виділення */ }
    }
  }

  function announce(text) {
    clearTimeout(announceTimer);
    el.announcer.textContent = '';
    announceTimer = setTimeout(() => {
      el.announcer.textContent = text;
    }, 40);
  }

  async function api(path, { method = 'GET', body = null } = {}) {
    const init = { method, headers: { Accept: 'application/json' } };
    if (method !== 'GET') {
      init.headers['Content-Type'] = 'application/json';
      init.body = JSON.stringify(body ?? {});
    }
    const response = await fetch(path, init);
    if (!response.ok) throw new Error(`HTTP ${response.status}`);
    return response.json();
  }

  // ------------------------------------------------------------- відображення

  function render() {
    document.body.dataset.view = state.view;
    el['view-idle'].hidden = state.view !== 'idle';
    el['view-working'].hidden = state.view !== 'working';
    el['view-done'].hidden = state.view !== 'done';
    el['view-error'].hidden = state.view !== 'error';
    el.main.setAttribute('aria-busy', state.view === 'working' || state.awaitingWork ? 'true' : 'false');

    // Поле вводу та підказки
    el.field.classList.toggle('has-error', Boolean(state.fieldError));
    if (state.fieldError) el.url.setAttribute('aria-invalid', 'true');
    else el.url.removeAttribute('aria-invalid');
    el['url-error'].hidden = !state.fieldError;
    setText(el['url-error-text'], state.fieldError);
    el.notice.hidden = !state.notice;
    setText(el['notice-title'], state.notice ? state.notice.title : '');
    setText(el['notice-text'], state.notice ? state.notice.message : '');
    setText(el.hint, state.hint);
    el.hint.classList.toggle('is-strong', state.hint !== DEFAULT_HINT);

    const locked = state.awaitingWork || state.submitting || state.pasting;
    el['submit-btn'].disabled = !el.url.value.trim() || locked;
    el['paste-btn'].disabled = locked;

    renderWorking();
    renderDone();
    renderError();
    renderFooter();
  }

  function renderWorking() {
    const job = state.job;
    if (!job || job.state !== 'working') return;

    const title = typeof job.title === 'string' ? job.title.trim() : '';
    setText(el['work-track'], title);
    el['work-track'].hidden = !title;

    let stage = 'Перевіряю посилання…';
    let indeterminate = true;
    let percent = null;

    if (job.phase === 'downloading') {
      const raw = job.percent;
      if (raw !== null && raw !== undefined && Number.isFinite(Number(raw))) {
        percent = Math.max(0, Math.min(100, Math.round(Number(raw))));
        stage = `Отримую аудіо… ${percent}%`;
        indeterminate = false;
      } else {
        stage = 'Отримую аудіо…';
      }
    } else if (job.phase === 'converting') {
      stage = 'Конвертую в MP3…';
    } else if (job.phase === 'saving') {
      stage = 'Зберігаю MP3…';
    }

    if (state.cancelling) stage = 'Скасовую…';
    setText(el['work-stage'], stage);

    el.progress.classList.toggle('is-indeterminate', indeterminate);
    if (indeterminate) {
      el['progress-fill'].style.width = '';
      el.progress.removeAttribute('aria-valuenow');
      el.progress.setAttribute('aria-valuetext', 'Виконується');
    } else {
      el['progress-fill'].style.width = `${percent}%`;
      el.progress.setAttribute('aria-valuenow', String(percent));
      el.progress.removeAttribute('aria-valuetext');
    }

    el['cancel-btn'].disabled = state.cancelling;
    setText(el['cancel-btn'], state.cancelling ? 'Скасовую…' : 'Скасувати');
  }

  function renderDone() {
    const job = state.job;
    if (!job || job.state !== 'done') return;
    setText(el['done-name'], job.file_name || '');
    const parts = [];
    if (job.quality) parts.push(job.quality);
    const size = formatSize(Number(job.size_bytes));
    if (size) parts.push(size);
    setText(el['done-meta'], parts.join(' · '));
    setText(el['done-folder'], job.folder_display || job.folder || state.folderDisplay || '');
  }

  function renderError() {
    const job = state.job;
    if (!job || job.state !== 'error') return;
    setText(el['err-title'], job.title || 'Не вдалося');
    setText(el['err-message'], job.message || 'Щось пішло не так. Спробуйте ще раз.');
    const details = typeof job.details === 'string' ? job.details.trim() : '';
    el['err-details'].hidden = !details;
    setText(el['err-details-text'], details);
    if (!details) el['err-details'].open = false;
    el['retry-btn'].disabled = state.submitting;
    setText(el['retry-btn'], state.submitting ? 'Пробую ще раз…' : 'Спробувати ще раз');
  }

  function renderFooter() {
    setText(el['folder-display'], state.folderDisplay || '…');
    el['change-folder-btn'].disabled = state.selectingFolder;
    setText(el['change-folder-btn'], state.selectingFolder ? 'Вибір…' : 'Змінити');

    const sc = state.sc || {};
    let status = 'SoundCloud';
    let hint = '';
    let actionLabel = '';
    let action = '';

    if (sc.state === 'not_configured') {
      status = 'SoundCloud · не налаштовано';
      hint = 'Щоб увімкнути SoundCloud, додайте ключі застосунку у файл .env (див. README).';
    } else if (sc.state === 'disconnected') {
      actionLabel = 'Увійти в SoundCloud';
      action = 'login';
    } else if (sc.state === 'pending') {
      status = 'Очікуємо вхід у браузері…';
    } else if (sc.state === 'connected') {
      status = 'SoundCloud: підключено';
      actionLabel = 'Вийти';
      action = 'logout';
    }

    setText(el['sc-status'], status);
    if (hint) el['sc-status'].setAttribute('title', hint);
    else el['sc-status'].removeAttribute('title');

    if (action) {
      el['sc-action-btn'].hidden = false;
      setText(el['sc-action-btn'], actionLabel);
      el['sc-action-btn'].dataset.action = action;
      el['sc-action-btn'].disabled = Boolean(state.scBusy);
    } else {
      el['sc-action-btn'].hidden = true;
      el['sc-action-btn'].disabled = false;
      delete el['sc-action-btn'].dataset.action;
    }

    el['sc-error'].hidden = !state.scError;
    setText(el['sc-error'], state.scError);
  }

  // ------------------------------------------------------------- стан завдання

  function clearWorkTimer() {
    if (state.workTimer !== null) {
      clearTimeout(state.workTimer);
      state.workTimer = null;
    }
  }

  function enterWorking() {
    state.awaitingWork = false;
    state.view = 'working';
    if (!state.job || state.job.state !== 'working') {
      state.job = { state: 'working', title: null, phase: 'resolving', percent: null };
    }
    render();
    focusEl(el['work-heading']);
    announce('Отримую MP3.');
  }

  function onWorkDelayElapsed() {
    state.workTimer = null;
    if (!state.awaitingWork) return;
    enterWorking();
  }

  function handleFinal(job) {
    clearWorkTimer();
    state.awaitingWork = false;
    state.job = job;

    if (job.state === 'done') {
      state.view = 'done';
      state.fieldError = '';
      state.notice = null;
      state.hint = DEFAULT_HINT;
      state.cancelling = false;
      render();
      focusEl(el['done-heading']);
      announce(`Готово. ${job.file_name || 'Файл'} збережено.`);
      return;
    }

    if (job.state === 'error') {
      state.view = 'error';
      state.cancelling = false;
      render();
      focusEl(el['err-title']);
      announce('Не вдалося. ' + [job.title, job.message].filter(Boolean).join('. '));
      return;
    }

    if (job.state === 'notice') {
      state.view = 'idle';
      state.fieldError = '';
      state.cancelling = false;
      state.notice = { title: job.title || '', message: job.message || '' };
      state.hint = DEFAULT_HINT;
      render();
      focusUrl();
      announce([state.notice.title, state.notice.message].filter(Boolean).join('. '));
      return;
    }

    // Скасовано або скинуто.
    state.view = 'idle';
    state.fieldError = '';
    state.notice = null;
    state.cancelling = false;
    state.hint = job.cancelled ? 'Скасовано' : DEFAULT_HINT;
    render();
    focusUrl(true);
    if (job.cancelled) announce('Скасовано.');
  }

  function adoptInitialJob(job) {
    state.job = job;
    state.cancelling = false;
    state.fieldError = '';
    if (job.state === 'working') {
      state.view = 'working';
      render();
      focusEl(el['work-heading']);
    } else if (job.state === 'done') {
      state.view = 'done';
      render();
      focusEl(el['done-heading']);
    } else if (job.state === 'error') {
      state.view = 'error';
      render();
      focusEl(el['err-title']);
    } else if (job.state === 'notice') {
      state.view = 'idle';
      state.notice = { title: job.title || '', message: job.message || '' };
      state.hint = DEFAULT_HINT;
      render();
      focusUrl();
    } else {
      state.view = 'idle';
      state.notice = null;
      state.hint = job.cancelled ? 'Скасовано' : DEFAULT_HINT;
      render();
      focusUrl();
    }
  }

  function updateChrome(snapshot, initial) {
    if (typeof snapshot.folder_display === 'string' && snapshot.folder_display) {
      state.folderDisplay = snapshot.folder_display;
    }
    if (snapshot.soundcloud && typeof snapshot.soundcloud === 'object') {
      const previous = state.sc ? state.sc.state : 'unknown';
      state.sc = snapshot.soundcloud;
      if (!initial && previous === 'pending' && state.sc.state === 'connected') {
        announce('SoundCloud підключено.');
      }
    }
    renderFooter();
  }

  function applySnapshot(snapshot) {
    if (!snapshot || typeof snapshot !== 'object') return;
    const initial = !state.initialized;
    state.initialized = true;
    updateChrome(snapshot, initial);

    const job = snapshot.job && typeof snapshot.job === 'object' ? snapshot.job : { state: 'idle' };
    if (initial) {
      adoptInitialJob(job);
      return;
    }

    if (state.awaitingWork) {
      if (job.state === 'working') {
        state.job = job;
        return;
      }
      // Завдання завершилося швидше за 300 мс — одразу показуємо результат.
      handleFinal(job);
      return;
    }

    if (state.view === 'working') {
      if (job.state === 'working') {
        state.job = job;
        renderWorking();
      } else {
        handleFinal(job);
      }
      return;
    }

    // Поза роботою сервер усе ще виконує завдання (наприклад, після відповіді «busy»).
    if (job.state === 'working' && !state.submitting) {
      state.job = job;
      state.view = 'working';
      state.cancelling = false;
      render();
      focusEl(el['work-heading']);
    }
  }

  // -------------------------------------------------------------- опитування

  function nextDelay() {
    if (state.awaitingWork || state.view === 'working' || (state.sc && state.sc.state === 'pending')) {
      return POLL_FAST_MS;
    }
    return POLL_SLOW_MS;
  }

  function schedulePoll(delay) {
    clearTimeout(pollTimer);
    pollTimer = setTimeout(pollOnce, delay);
  }

  function kickPoll() {
    schedulePoll(80);
  }

  async function pollOnce() {
    if (pollInFlight) {
      pollQueued = true;
      return;
    }
    pollInFlight = true;
    const myEpoch = epoch;
    try {
      const snapshot = await api('/api/status');
      if (myEpoch === epoch) applySnapshot(snapshot);
    } catch (_) {
      // Сервер тимчасово недоступний — просто пробуємо ще раз за розкладом.
    } finally {
      pollInFlight = false;
      if (pollQueued) {
        pollQueued = false;
        schedulePoll(0);
      } else {
        schedulePoll(nextDelay());
      }
    }
  }

  // ------------------------------------------------------------------ дії

  async function submitUrl(rawUrl) {
    if (state.submitting || state.awaitingWork || state.pasting) return;
    const url = String(rawUrl ?? el.url.value).trim();
    if (!url) {
      focusUrl();
      return;
    }

    const previousView = state.view;
    state.submitting = true;
    state.fieldError = '';
    state.notice = null;
    state.hint = DEFAULT_HINT;
    render();

    let response;
    try {
      response = await api('/api/convert', { method: 'POST', body: { url } });
    } catch (_) {
      state.submitting = false;
      if (previousView === 'idle') {
        state.view = 'idle';
        state.fieldError = NETWORK_FAIL;
        render();
        focusUrl();
      } else {
        render();
        announce(NETWORK_FAIL);
      }
      return;
    }
    state.submitting = false;

    if (response && response.accepted) {
      state.submittedUrl = url;
      state.awaitingWork = true;
      state.cancelling = false;
      state.view = 'idle';
      state.job = { state: 'working', title: null, phase: 'resolving', percent: null };
      epoch += 1;
      clearWorkTimer();
      state.workTimer = setTimeout(onWorkDelayElapsed, WORK_DELAY_MS);
      render();
      if (previousView !== 'idle') focusUrl();
      kickPoll();
      return;
    }

    const kind = response && response.kind;
    if (kind === 'invalid') {
      state.view = 'idle';
      state.fieldError = (response && response.message) || INVALID_FALLBACK;
      render();
      focusUrl();
    } else if (kind === 'notice') {
      state.view = 'idle';
      state.notice = {
        title: (response && response.title) || '',
        message: (response && response.message) || '',
      };
      render();
      if (previousView !== 'idle') focusUrl();
      announce([state.notice.title, state.notice.message].filter(Boolean).join('. '));
    } else if (kind === 'busy') {
      if (previousView !== 'idle') {
        state.view = 'idle';
        render();
      }
      kickPoll();
    } else {
      if (previousView === 'idle') {
        state.view = 'idle';
        state.fieldError = 'Не вдалося почати. Спробуйте ще раз.';
        render();
        focusUrl();
      } else {
        render();
        announce('Не вдалося почати. Спробуйте ще раз.');
      }
      kickPoll();
    }
  }

  function retry() {
    if (state.submitting) return;
    const url = state.submittedUrl || el.url.value.trim();
    if (!url) {
      backToIdle({ clearField: false });
      return;
    }
    if (el.url.value !== url) el.url.value = url;
    submitUrl(url);
  }

  async function cancelWork() {
    if (state.view !== 'working' || state.cancelling) return;
    state.cancelling = true;
    renderWorking();
    try {
      const response = await api('/api/cancel', { method: 'POST', body: {} });
      if (!response || !response.ok) {
        state.cancelling = false;
        renderWorking();
      }
    } catch (_) {
      state.cancelling = false;
      renderWorking();
    }
    kickPoll();
  }

  async function backToIdle({ clearField = false } = {}) {
    clearWorkTimer();
    state.awaitingWork = false;
    state.submitting = false;
    state.cancelling = false;
    state.fieldError = '';
    state.notice = null;
    state.hint = DEFAULT_HINT;
    if (clearField) {
      el.url.value = '';
      state.submittedUrl = '';
    }
    state.view = 'idle';
    epoch += 1;
    render();
    focusUrl(true);
    try {
      await api('/api/reset', { method: 'POST', body: {} });
    } catch (_) { /* наступне подання все одно почне нове завдання */ }
    kickPoll();
  }

  async function pasteFromClipboard() {
    if (state.pasting || state.submitting || state.awaitingWork) return;
    state.pasting = true;
    render();
    try {
      const response = await api('/api/paste', { method: 'POST', body: {} });
      const text = response && typeof response.text === 'string' ? response.text.trim() : '';
      if (text) {
        el.url.value = text;
        onInput();
        focusUrl(true);
      } else {
        focusUrl();
      }
    } catch (_) {
      focusUrl();
    } finally {
      state.pasting = false;
      render();
    }
  }

  async function openFolder() {
    el['open-folder-btn'].disabled = true;
    try {
      const response = await api('/api/open-folder', { method: 'POST', body: {} });
      if (!response || !response.ok) announce('Не вдалося відкрити теку.');
    } catch (_) {
      announce('Не вдалося відкрити теку.');
    } finally {
      el['open-folder-btn'].disabled = false;
    }
  }

  async function chooseFolder() {
    if (state.selectingFolder) return;
    state.selectingFolder = true;
    renderFooter();
    try {
      const response = await api('/api/choose-folder', { method: 'POST', body: {} });
      if (response && response.ok) {
        if (response.folder_display) state.folderDisplay = response.folder_display;
        announce(`Тека збереження: ${state.folderDisplay}.`);
      }
    } catch (_) {
      announce('Не вдалося змінити теку. Спробуйте ще раз.');
    } finally {
      state.selectingFolder = false;
      renderFooter();
    }
  }

  async function onSoundCloudAction() {
    const action = el['sc-action-btn'].dataset.action;
    if (!action || state.scBusy) return;
    state.scBusy = true;
    state.scError = '';
    renderFooter();
    try {
      if (action === 'login') {
        const response = await api('/api/soundcloud/login', { method: 'POST', body: {} });
        if (response && response.ok) {
          state.sc = { ...(state.sc || {}), state: 'pending', login_pending: true };
          announce('Відкрито браузер для входу в SoundCloud. Завершіть вхід і повернітеся у вікно.');
        } else {
          state.scError = (response && response.message) || 'Не вдалося почати вхід у SoundCloud.';
        }
      } else if (action === 'logout') {
        const response = await api('/api/soundcloud/logout', { method: 'POST', body: {} });
        if (response && response.ok) {
          const configured = Boolean(state.sc && state.sc.configured);
          state.sc = {
            ...(state.sc || {}),
            state: configured ? 'disconnected' : 'not_configured',
            login_pending: false,
          };
          state.scError = '';
          announce('Ви вийшли з SoundCloud.');
        } else {
          state.scError = 'Не вдалося вийти з SoundCloud.';
        }
      }
    } catch (_) {
      state.scError = NETWORK_FAIL;
    }
    state.scBusy = false;
    renderFooter();
    kickPoll();
  }

  function onInput() {
    state.fieldError = '';
    state.notice = null;
    state.hint = DEFAULT_HINT;
    render();
  }

  function onKeyDown(event) {
    if (event.key !== 'Escape' || event.isComposing) return;

    if (state.view === 'working') {
      event.preventDefault();
      cancelWork();
      return;
    }
    if (state.awaitingWork) return;

    if (state.view === 'idle') {
      if (el.url.value || state.fieldError || state.notice) {
        event.preventDefault();
        el.url.value = '';
        state.fieldError = '';
        state.notice = null;
        state.hint = DEFAULT_HINT;
        render();
        focusUrl();
      }
      return;
    }

    if (state.view === 'done' || state.view === 'error') {
      if (state.submitting) return;
      event.preventDefault();
      backToIdle({ clearField: true });
    }
  }

  function bindEvents() {
    el['view-idle'].addEventListener('submit', (event) => {
      event.preventDefault();
      submitUrl();
    });
    el.url.addEventListener('input', onInput);
    el['paste-btn'].addEventListener('click', pasteFromClipboard);
    el['cancel-btn'].addEventListener('click', cancelWork);
    el['retry-btn'].addEventListener('click', retry);
    el['err-back-btn'].addEventListener('click', () => backToIdle({ clearField: true }));
    el['again-btn'].addEventListener('click', () => backToIdle({ clearField: true }));
    el['open-folder-btn'].addEventListener('click', openFolder);
    el['change-folder-btn'].addEventListener('click', chooseFolder);
    el['sc-action-btn'].addEventListener('click', onSoundCloudAction);
    document.addEventListener('keydown', onKeyDown);
    document.addEventListener('visibilitychange', () => {
      if (!document.hidden) kickPoll();
    });
    window.addEventListener('focus', kickPoll);
  }

  async function init() {
    bindEvents();
    render();
    focusUrl();
    try {
      const snapshot = await api('/api/status');
      applySnapshot(snapshot);
    } catch (_) { /* перший poll спробує ще раз */ }
    schedulePoll(400);
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init, { once: true });
  } else {
    init();
  }
})();
