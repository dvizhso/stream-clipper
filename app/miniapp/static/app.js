/* Stream Clipper Mini App — интерфейс владельца.
 * Данные приходят только из API мини-приложения (проверка Telegram initData).
 * Видео в интерфейсе не воспроизводится: кнопки отправки просят бота прислать ролик в чат.
 */
(() => {
  'use strict';

  const TG = window.Telegram && window.Telegram.WebApp ? window.Telegram.WebApp : null;
  const initData = TG && typeof TG.initData === 'string' ? TG.initData : '';
  const RING_CIRCUMFERENCE = 2 * Math.PI * 23;
  const RING_SVG =
    '<svg viewBox="0 0 56 56" aria-hidden="true">' +
    '<circle class="ring__track" cx="28" cy="28" r="23"></circle>' +
    '<circle class="ring__value" cx="28" cy="28" r="23"></circle>' +
    '</svg>';
  const PLATFORM_ICONS = { tiktok: '🎵', instagram: '📸', youtube: '▶️' };
  const ACTION_BUSY_LABELS = {
    send: 'Отправляем в чат…',
    approve: 'Одобряем…',
    reject: 'Отклоняем…',
    retry: 'Запускаем…',
  };
  const ACTION_PATHS = {
    send: 'send-video',
    approve: 'approve',
    reject: 'reject',
    retry: 'retry',
  };
  const DEFAULT_GATE_TITLE = 'Откройте приложение из Telegram';
  const DEFAULT_GATE_TEXT =
    'Это защищённая панель владельца Stream Clipper. Данные доступны только внутри Telegram — по кнопке меню бота.';

  const state = {
    data: null,
    tab: 'clips',
    filter: 'all',
    busy: new Set(),
    confirming: null,
    loading: false,
    animateNext: true,
  };

  const els = {};
  let toastTimer = null;
  let confirmTimer = null;
  let refreshTimer = null;

  // ------------------------------------------------------------------
  // Утилиты
  // ------------------------------------------------------------------

  function $(id) {
    return document.getElementById(id);
  }

  function el(tag, className, text) {
    const node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function spinner() {
    return el('span', 'btn__spinner');
  }

  function prefersReducedMotion() {
    return Boolean(
      window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches
    );
  }

  function markEnter(node, index, animate) {
    if (animate) {
      node.classList.add('enter');
      node.style.setProperty('--i', String(Math.min(index, 8)));
    }
    return node;
  }

  function safeHttpUrl(value) {
    return typeof value === 'string' && /^https?:\/\//i.test(value) ? value : null;
  }

  function hashString(text) {
    let hash = 0;
    for (let i = 0; i < text.length; i += 1) {
      hash = (hash * 31 + text.charCodeAt(i)) >>> 0;
    }
    return hash;
  }

  function greetingByHour() {
    const hour = new Date().getHours();
    if (hour < 5) return 'Доброй ночи,';
    if (hour < 12) return 'Доброе утро,';
    if (hour < 18) return 'Добрый день,';
    return 'Добрый вечер,';
  }

  function plural(count, one, few, many) {
    const mod10 = count % 10;
    const mod100 = count % 100;
    if (mod10 === 1 && mod100 !== 11) return one;
    if (mod10 >= 2 && mod10 <= 4 && (mod100 < 12 || mod100 > 14)) return few;
    return many;
  }

  // ------------------------------------------------------------------
  // Тема Telegram
  // ------------------------------------------------------------------

  function applyTheme() {
    const root = document.documentElement;
    let scheme = 'dark';
    if (TG) {
      if (TG.colorScheme === 'light') scheme = 'light';
      else if (TG.colorScheme === 'dark') scheme = 'dark';
      const params = TG.themeParams || {};
      if (params.bg_color) root.style.setProperty('--bg', params.bg_color);
      if (params.secondary_bg_color) root.style.setProperty('--bg-soft', params.secondary_bg_color);
      if (params.text_color) root.style.setProperty('--text', params.text_color);
      if (params.hint_color) root.style.setProperty('--muted', params.hint_color);
    } else if (window.matchMedia && window.matchMedia('(prefers-color-scheme: light)').matches) {
      scheme = 'light';
    }
    root.dataset.theme = scheme;
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute('content', scheme === 'light' ? '#eef1fb' : '#080b16');
  }

  function setupTelegram() {
    if (!TG) return;
    try {
      TG.ready();
      TG.expand();
      if (typeof TG.setHeaderColor === 'function') TG.setHeaderColor('secondary_bg_color');
      if (typeof TG.setBackgroundColor === 'function') TG.setBackgroundColor('bg_color');
      if (typeof TG.onEvent === 'function') TG.onEvent('themeChanged', applyTheme);
    } catch (_error) {
      /* Внешний вид приложения не должен ломаться из-за ограничений клиента Telegram. */
    }
  }

  // ------------------------------------------------------------------
  // API
  // ------------------------------------------------------------------

  async function api(path, options = {}) {
    const headers = Object.assign({ Accept: 'application/json' }, options.headers || {});
    if (initData) headers['X-Telegram-Init-Data'] = initData;
    let body = options.body;
    if (body && typeof body !== 'string') {
      headers['Content-Type'] = 'application/json';
      body = JSON.stringify(body);
    }
    let response;
    try {
      response = await fetch(path, {
        method: options.method || 'GET',
        headers,
        body,
        credentials: 'same-origin',
        cache: 'no-store',
      });
    } catch (_networkError) {
      const error = new Error('Нет связи с сервером. Проверьте интернет и попробуйте ещё раз.');
      error.network = true;
      throw error;
    }
    let payload = null;
    try {
      payload = await response.json();
    } catch (_parseError) {
      payload = null;
    }
    if (!response.ok || !payload || payload.ok === false) {
      const error = new Error(
        (payload && payload.error) || 'Сервер не ответил. Попробуйте ещё раз чуть позже.'
      );
      error.status = response.status;
      throw error;
    }
    return payload;
  }

  // ------------------------------------------------------------------
  // Тосты
  // ------------------------------------------------------------------

  function showToast(message, tone = 'ok') {
    if (!message) return;
    els.toastText.textContent = message;
    els.toastIcon.textContent = tone === 'error' ? '!' : '✓';
    els.toast.classList.toggle('toast--error', tone === 'error');
    els.toast.classList.add('is-visible');
    if (toastTimer) clearTimeout(toastTimer);
    toastTimer = setTimeout(
      () => els.toast.classList.remove('is-visible'),
      tone === 'error' ? 4200 : 2800
    );
  }

  // ------------------------------------------------------------------
  // Экран входа / ошибок
  // ------------------------------------------------------------------

  function showGate(options = {}) {
    const auth = options.auth !== false;
    els.main.hidden = true;
    els.loading.hidden = true;
    els.errorBanner.hidden = true;
    els.gate.hidden = false;
    els.gateTitle.textContent = options.title || (auth ? DEFAULT_GATE_TITLE : 'Нет связи с сервером');
    els.gateText.textContent = options.message || DEFAULT_GATE_TEXT;
    els.gateSteps.hidden = !auth;
    els.gate.classList.remove('reveal');
    void els.gate.offsetWidth;
    els.gate.classList.add('reveal');
  }

  function hideGate() {
    els.gate.hidden = true;
  }

  // ------------------------------------------------------------------
  // Загрузка состояния
  // ------------------------------------------------------------------

  async function refresh(options = {}) {
    if (state.loading) return;
    if (!initData) {
      showGate({});
      return;
    }
    const silent = Boolean(options.silent);
    state.loading = true;
    els.refreshBtn.classList.add('is-spinning');
    if (options.manual) els.refreshBtn.disabled = true;
    try {
      const data = await api('/api/miniapp/state');
      state.data = data;
      hideGate();
      els.loading.hidden = true;
      els.errorBanner.hidden = true;
      els.main.hidden = false;
      renderAll({ animate: state.animateNext });
      state.animateNext = false;
    } catch (error) {
      if (error.status === 401 || error.status === 403) {
        showGate({ message: error.message });
      } else if (state.data) {
        if (!silent) {
          els.errorBanner.hidden = false;
          els.errorText.textContent = error.message || 'Не удалось обновить данные.';
        }
      } else {
        showGate({ auth: false, message: error.message || 'Не удалось загрузить данные.' });
      }
    } finally {
      state.loading = false;
      els.refreshBtn.classList.remove('is-spinning');
      els.refreshBtn.disabled = false;
    }
  }

  function startAutoRefresh() {
    if (refreshTimer) clearInterval(refreshTimer);
    refreshTimer = setInterval(() => {
      if (document.hidden || !initData || !state.data || state.loading || state.busy.size > 0) return;
      refresh({ silent: true });
    }, 20000);
  }

  // ------------------------------------------------------------------
  // Отрисовка: шапка, hero, бейджи
  // ------------------------------------------------------------------

  function animateNumber(node, value, animate) {
    const target = Number(value) || 0;
    if (!animate || prefersReducedMotion() || target === 0) {
      node.textContent = String(target);
      return;
    }
    const started = performance.now();
    const duration = 620;
    const tick = (now) => {
      const progress = Math.min(1, (now - started) / duration);
      const eased = 1 - Math.pow(1 - progress, 3);
      node.textContent = String(Math.round(target * eased));
      if (progress < 1) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  function renderViewer() {
    const viewer = state.data.viewer || {};
    const first = String(viewer.first_name || '').trim();
    els.viewerLine.textContent = first ? `Панель управления · ${first}` : 'Панель управления';
  }

  function statTile(value, label, modifier, animate) {
    const tile = el('div', 'stat' + (modifier ? ` ${modifier}` : ''));
    const number = el('span', 'stat__value');
    animateNumber(number, value, animate);
    tile.appendChild(number);
    tile.appendChild(el('span', 'stat__label', label));
    return tile;
  }

  function renderHero(animate) {
    const data = state.data;
    const system = data.system;
    const stats = data.stats;
    const viewer = data.viewer || {};
    const first = String(viewer.first_name || '').trim();

    els.greeting.textContent = first ? `${greetingByHour()} ${first}` : greetingByHour().replace(',', '');
    els.quickToggleLabel.textContent = system.is_running ? 'Работает' : 'На паузе';
    els.quickToggle.classList.toggle('is-paused', !system.is_running);
    els.quickToggle.disabled = state.busy.has('system');
    els.quickToggle.title = system.is_running
      ? 'Нажмите, чтобы поставить обработку на паузу'
      : 'Нажмите, чтобы запустить обработку';
    els.quickToggle.setAttribute(
      'aria-label',
      system.is_running ? 'Обработка работает. Поставить на паузу' : 'Обработка на паузе. Запустить'
    );

    if (system.is_running) {
      const updated = system.updated_at_label ? ` · обновлено ${system.updated_at_label}` : '';
      els.systemNote.textContent = `Система работает и берёт новые задачи в обработку${updated}.`;
    } else {
      const paused = system.paused_at_label ? ` с ${system.paused_at_label}` : '';
      els.systemNote.textContent = `Обработка на паузе${paused}. Нажмите «На паузе», чтобы запустить её снова.`;
    }

    els.statsGrid.replaceChildren(
      statTile(stats.streamers_total, 'Стримеров', '', animate),
      statTile(stats.clips_total, 'Нарезок', '', animate),
      statTile(stats.clips_pending_review, 'Ждут проверки', stats.clips_pending_review > 0 ? 'stat--warm' : '', animate),
      statTile(stats.publications_published, 'Опубликовано', stats.publications_published > 0 ? 'stat--ok' : '', animate)
    );
  }

  function setBadge(node, count) {
    if (count > 0) {
      node.textContent = count > 99 ? '99+' : String(count);
      node.hidden = false;
    } else {
      node.hidden = true;
    }
  }

  function renderBadges() {
    const stats = state.data.stats;
    setBadge(els.tabClipsBadge, stats.clips_pending_review);
    setBadge(els.tabStreamersBadge, stats.streamers_total);
    setBadge(els.tabPubsBadge, stats.publications_published);
  }

  function renderUpdated() {
    const iso = state.data.generated_at;
    if (!iso) {
      els.updatedAt.textContent = '';
      return;
    }
    const date = new Date(iso);
    if (Number.isNaN(date.getTime())) {
      els.updatedAt.textContent = '';
      return;
    }
    const time = date.toLocaleTimeString('ru-RU', { hour: '2-digit', minute: '2-digit' });
    els.updatedAt.textContent = `Обновлено в ${time}`;
  }

  // ------------------------------------------------------------------
  // Отрисовка: нарезки
  // ------------------------------------------------------------------

  function emptyState(icon, title, text, animate) {
    const box = el('div', 'empty');
    if (animate) {
      box.classList.add('enter');
      box.style.setProperty('--i', '0');
    }
    box.appendChild(el('div', 'empty__icon', icon));
    box.appendChild(el('h3', 'empty__title', title));
    box.appendChild(el('p', 'empty__text', text));
    return box;
  }

  function filteredClips() {
    const clips = state.data.clips || [];
    if (state.filter === 'pending') return clips.filter((clip) => clip.is_pending);
    if (state.filter === 'ready') return clips.filter((clip) => clip.can_send_video);
    if (state.filter === 'failed') return clips.filter((clip) => clip.status === 'failed');
    return clips;
  }

  function animateRing(ring, score, index, animate) {
    const value = ring.querySelector('.ring__value');
    if (!value) return;
    const safeScore = Math.max(0, Math.min(100, Number(score) || 0));
    const target = RING_CIRCUMFERENCE * (1 - safeScore / 100);
    value.style.strokeDasharray = String(RING_CIRCUMFERENCE);
    if (animate && !prefersReducedMotion()) {
      value.style.strokeDashoffset = String(RING_CIRCUMFERENCE);
      setTimeout(() => {
        value.style.strokeDashoffset = String(target);
      }, 140 + Math.min(index, 8) * 55);
    } else {
      value.style.strokeDashoffset = String(target);
    }
  }

  function actionButton(action, clipId, label, className) {
    const key = `${action}:${clipId}`;
    const button = el('button', className);
    button.type = 'button';
    button.dataset.action = action;
    button.dataset.id = String(clipId);
    if (state.busy.has(key)) {
      button.disabled = true;
      button.appendChild(spinner());
      button.appendChild(el('span', '', ACTION_BUSY_LABELS[action] || 'Подождите…'));
    } else {
      button.textContent = label;
    }
    return button;
  }

  function buildClipCard(clip, index, animate) {
    const card = markEnter(
      el('article', 'card clip' + (clip.is_pending ? ' is-pending' : '')),
      index,
      animate
    );
    card.dataset.clipId = String(clip.id);

    const top = el('div', 'clip__top');
    const ringClass = clip.score >= 80 ? 'ring--high' : clip.score >= 60 ? 'ring--mid' : 'ring--low';
    const ring = el('div', `ring ${ringClass}`);
    ring.title = `Оценка момента: ${clip.score} из 100`;
    ring.innerHTML = RING_SVG; // статичная разметка кольца, данные не подставляются
    ring.appendChild(el('span', 'ring__num', clip.score));
    animateRing(ring, clip.score, index, animate);
    top.appendChild(ring);

    const head = el('div', 'clip__head');
    const titleRow = el('div', 'clip__title-row');
    titleRow.appendChild(el('h3', 'clip__streamer', `#${clip.id} · ${clip.streamer_name}`));
    titleRow.appendChild(el('span', `badge badge--${clip.status_tone || 'neutral'}`, clip.status_label));
    head.appendChild(titleRow);

    const sub = el('div', 'clip__sub');
    sub.appendChild(el('span', '', `⏱ ${clip.duration_label}`));
    if (clip.created_at_label) sub.appendChild(el('span', '', `🕒 ${clip.created_at_label}`));
    head.appendChild(sub);
    top.appendChild(head);
    card.appendChild(top);

    const chips = el('div', 'clip__chips');
    if (clip.category_label) chips.appendChild(el('span', 'pill pill--category', clip.category_label));
    if (clip.has_video) chips.appendChild(el('span', 'pill', '🎞 Видео готово'));
    if (!clip.has_video && clip.is_pending) chips.appendChild(el('span', 'pill', '⏳ Видео ещё собирается'));
    if (chips.childNodes.length > 0) card.appendChild(chips);

    if (clip.explanation) {
      const details = el('details', 'clip__explain');
      details.appendChild(el('summary', '', 'Почему выбран этот момент'));
      details.appendChild(el('p', '', clip.explanation));
      card.appendChild(details);
    }

    if (clip.description) card.appendChild(el('p', 'clip__desc', clip.description));
    if (Array.isArray(clip.hashtags) && clip.hashtags.length > 0) {
      const tags = el('div', 'clip__tags');
      clip.hashtags.forEach((tag) => tags.appendChild(el('span', 'tag', tag)));
      card.appendChild(tags);
    }
    if (clip.error_message) card.appendChild(el('div', 'clip__error', `⚠️ ${clip.error_message}`));
    if (clip.last_sent_to_chat_label) {
      card.appendChild(
        el('div', 'clip__sent', `Последний раз отправлено в чат: ${clip.last_sent_to_chat_label}`)
      );
    }

    const actions = el('div', 'clip__actions');
    if (clip.can_send_video) {
      const send = actionButton('send', clip.id, '📨 Отправить видео в чат', 'btn btn--primary');
      send.title = 'Бот пришлёт этот ролик в ваш личный чат с ботом';
      actions.appendChild(send);
    }
    if (clip.can_approve) {
      actions.appendChild(actionButton('approve', clip.id, '✅ Одобрить', 'btn btn--ok'));
    }
    if (clip.can_reject) {
      const confirming = state.confirming === `reject:${clip.id}`;
      const reject = actionButton(
        'reject',
        clip.id,
        confirming ? 'Точно отклонить?' : '❌ Отклонить',
        'btn btn--ghost' + (confirming ? ' is-confirming' : '')
      );
      actions.appendChild(reject);
    }
    if (clip.can_retry) {
      actions.appendChild(actionButton('retry', clip.id, '🔁 Повторить сборку', 'btn btn--soft'));
    }
    if (actions.childNodes.length > 0) card.appendChild(actions);

    return card;
  }

  function renderClips(animate) {
    els.clipFilters.querySelectorAll('.chip').forEach((chip) => {
      chip.classList.toggle('is-active', chip.dataset.filter === state.filter);
    });
    const list = els.clipsList;
    list.replaceChildren();
    const clips = filteredClips();
    const total = (state.data.clips || []).length;
    if (clips.length === 0) {
      if (total === 0) {
        list.appendChild(
          emptyState(
            '🎬',
            'Пока нет нарезок',
            'Отправьте разрешённое видео боту в чат — система найдёт яркий момент, соберёт вертикальный ролик и пришлёт его на проверку. Готовое видео по кнопке придёт прямо в чат с ботом.',
            animate
          )
        );
      } else if (state.filter === 'pending') {
        list.appendChild(
          emptyState('✅', 'На проверке ничего нет', 'Все готовые нарезки уже обработаны. Новые появятся после сборки.', animate)
        );
      } else if (state.filter === 'ready') {
        list.appendChild(
          emptyState('🎞', 'Готовых видео нет', 'Ролик появится здесь, когда сборка завершится.', animate)
        );
      } else {
        list.appendChild(
          emptyState('🛠', 'Ошибок сборки нет', 'Нарезки, которые не удалось собрать, появятся здесь — их можно перезапустить.', animate)
        );
      }
      return;
    }
    clips.forEach((clip, index) => list.appendChild(buildClipCard(clip, index, animate)));
  }

  // ------------------------------------------------------------------
  // Отрисовка: стримеры
  // ------------------------------------------------------------------

  function renderStreamers(animate) {
    const list = els.streamersList;
    list.replaceChildren();
    const streamers = state.data.streamers || [];
    if (streamers.length === 0) {
      list.appendChild(
        emptyState(
          '📡',
          'Стримеров пока нет',
          'Добавьте стримера командой /addstreamer в чате с ботом и подтвердите права на обработку и распространение его контента.',
          animate
        )
      );
      return;
    }
    streamers.forEach((streamer, index) => {
      const card = markEnter(el('article', 'card streamer'), index, animate);
      const top = el('div', 'streamer__top');

      const username = String(streamer.username || '?');
      const avatar = el('div', 'avatar', username.charAt(0).toUpperCase() || '?');
      const hue = hashString(username) % 360;
      avatar.style.setProperty('--avatar-a', `hsl(${hue} 86% 62%)`);
      avatar.style.setProperty('--avatar-b', `hsl(${(hue + 55) % 360} 86% 52%)`);
      top.appendChild(avatar);

      const info = el('div', 'streamer__info');
      const nameRow = el('h3', 'streamer__name');
      nameRow.appendChild(el('span', '', `@${username}`));
      const tone = streamer.permission_tone === 'ok' ? 'ok' : streamer.permission_tone === 'bad' ? 'bad' : 'warn';
      nameRow.appendChild(el('span', `badge badge--${tone}`, `Права: ${streamer.permission_label}`));
      info.appendChild(nameRow);
      const meta = [];
      if (streamer.language) meta.push(`Язык: ${String(streamer.language).toUpperCase()}`);
      if (streamer.permission_verified_at_label) meta.push(`Проверено: ${streamer.permission_verified_at_label}`);
      info.appendChild(el('span', 'streamer__handle', meta.join(' · ') || 'Twitch-канал'));
      top.appendChild(info);
      card.appendChild(top);

      const flags = el('div', 'streamer__flags');
      flags.appendChild(
        el('span', `flag ${streamer.editing_allowed ? 'flag--ok' : ''}`, `${streamer.editing_allowed ? '✓' : '✕'} Монтаж`)
      );
      flags.appendChild(
        el(
          'span',
          `flag ${streamer.redistribution_allowed ? 'flag--ok' : ''}`,
          `${streamer.redistribution_allowed ? '✓' : '✕'} Распространение`
        )
      );
      if (!streamer.has_processing_permission) {
        flags.appendChild(el('span', 'flag flag--warn', 'Обработка недоступна'));
      }
      card.appendChild(flags);

      const bottom = el('div', 'streamer__bottom');
      const source = el('div', 'streamer__source');
      source.appendChild(
        document.createTextNode(
          streamer.permission_source ? `Основание: ${streamer.permission_source}` : 'Основание права не указано'
        )
      );
      const channelUrl = safeHttpUrl(streamer.channel_url);
      if (channelUrl) {
        source.appendChild(document.createTextNode(' · '));
        const link = el('a', 'pub__link', 'Канал ↗');
        link.href = channelUrl;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        source.appendChild(link);
      }
      bottom.appendChild(source);

      const trackKey = `track:${streamer.id}`;
      const toggle = el('label', 'toggle');
      const input = document.createElement('input');
      input.type = 'checkbox';
      input.checked = Boolean(streamer.tracking_enabled);
      input.dataset.tracking = String(streamer.id);
      input.setAttribute('aria-label', `Отслеживание @${username}`);
      input.disabled = state.busy.has(trackKey);
      const track = el('span', 'toggle__track');
      track.appendChild(el('span', 'toggle__thumb'));
      toggle.appendChild(input);
      toggle.appendChild(track);
      toggle.appendChild(el('span', '', state.busy.has(trackKey) ? 'Сохраняем…' : 'Отслеживание'));
      bottom.appendChild(toggle);
      card.appendChild(bottom);

      list.appendChild(card);
    });
  }

  // ------------------------------------------------------------------
  // Отрисовка: публикации
  // ------------------------------------------------------------------

  function renderPublications(animate) {
    const accountsBox = els.accountsList;
    accountsBox.replaceChildren();
    const accounts = state.data.accounts || [];
    if (accounts.length === 0) {
      accountsBox.appendChild(
        el(
          'p',
          'accounts-empty',
          'Аккаунты TikTok, Instagram и YouTube Shorts пока не подключены. Подключение — в чате: «📤 Публикации» → подключить аккаунт.'
        )
      );
    } else {
      accounts.forEach((account) => {
        const chip = el('span', 'account');
        const connected = account.connection_status === 'connected';
        chip.appendChild(el('span', 'account__dot' + (connected ? '' : ' is-off')));
        chip.appendChild(el('span', '', account.platform_label));
        if (account.account_name && account.account_name !== '—') {
          chip.appendChild(el('span', 'account__name', account.account_name));
        }
        if (account.is_active) {
          const star = el('span', 'account__star', '★');
          star.title = 'Активный аккаунт';
          chip.appendChild(star);
        }
        if (!connected) chip.appendChild(el('span', 'account__name', `· ${account.connection_label}`));
        accountsBox.appendChild(chip);
      });
    }

    const list = els.publicationsList;
    list.replaceChildren();
    const publications = state.data.publications || [];
    if (publications.length === 0) {
      list.appendChild(
        emptyState(
          '📤',
          'Публикаций пока нет',
          'Одобренные нарезки публикуются только после отдельного подтверждения в разделе «📤 Публикации» в чате с ботом. Здесь появится результат.',
          animate
        )
      );
      return;
    }
    publications.forEach((pub, index) => {
      const card = markEnter(el('article', 'card pub'), index, animate);
      card.appendChild(el('div', 'pub__icon', PLATFORM_ICONS[pub.platform] || '📤'));
      const body = el('div', 'pub__body');
      const titleRow = el('div', 'pub__title');
      titleRow.appendChild(el('span', '', `Нарезка #${pub.clip_id}`));
      titleRow.appendChild(el('span', '', pub.platform_label));
      titleRow.appendChild(el('span', `badge badge--${pub.status_tone || 'neutral'}`, pub.status_label));
      body.appendChild(titleRow);

      const metaParts = [];
      if (pub.account_name) metaParts.push(`Аккаунт: ${pub.account_name}`);
      if (pub.published_at_label) metaParts.push(`Опубликовано: ${pub.published_at_label}`);
      else if (pub.created_at_label) metaParts.push(`Создано: ${pub.created_at_label}`);
      if (metaParts.length > 0) body.appendChild(el('div', 'pub__meta', metaParts.join(' · ')));
      if (pub.error_message) body.appendChild(el('div', 'pub__error', `⚠️ ${pub.error_message}`));
      const linkUrl = safeHttpUrl(pub.external_url);
      if (linkUrl) {
        const link = el('a', 'pub__link', 'Открыть публикацию ↗');
        link.href = linkUrl;
        link.target = '_blank';
        link.rel = 'noopener noreferrer';
        body.appendChild(link);
      }
      card.appendChild(body);
      list.appendChild(card);
    });
  }

  // ------------------------------------------------------------------
  // Отрисовка: система
  // ------------------------------------------------------------------

  function infoTile(value, label) {
    const tile = el('div', 'info-tile');
    tile.appendChild(el('span', 'info-tile__value', value));
    tile.appendChild(el('span', 'info-tile__label', label));
    return tile;
  }

  function renderSystem(animate) {
    const list = els.systemList;
    list.replaceChildren();
    const data = state.data;
    const system = data.system;
    const stats = data.stats;
    let index = 0;

    // 1. Управление обработкой
    const control = markEnter(el('section', 'card control'), index++, animate);
    const stateWrap = el('div', 'control__state');
    stateWrap.appendChild(el('span', 'control__dot' + (system.is_running ? '' : ' is-paused')));
    const controlText = el('div');
    controlText.appendChild(el('h3', 'control__title', system.is_running ? 'Обработка работает' : 'Обработка на паузе'));
    const controlNote = system.is_running
      ? `Новые видео и очереди обрабатываются. Состояние обновлено: ${system.updated_at_label || '—'}.`
      : `Новые задачи не берутся в работу${system.paused_at_label ? ` с ${system.paused_at_label}` : ''}.`;
    controlText.appendChild(el('p', 'control__text', controlNote));
    stateWrap.appendChild(controlText);
    control.appendChild(stateWrap);

    const busy = state.busy.has('system');
    const toggle = el('button', 'btn ' + (system.is_running ? 'btn--ghost' : 'btn--primary'));
    toggle.type = 'button';
    toggle.dataset.systemAction = system.is_running ? 'pause' : 'resume';
    toggle.disabled = busy;
    if (busy) {
      toggle.appendChild(spinner());
      toggle.appendChild(el('span', '', 'Применяем…'));
    } else {
      toggle.textContent = system.is_running ? '⏸ Пауза' : '▶️ Запустить';
    }
    control.appendChild(toggle);
    list.appendChild(control);

    // 2. Как работает доставка видео
    const note = markEnter(el('section', 'note-card'), index++, animate);
    note.appendChild(el('div', 'note-card__icon', '💬'));
    const noteBody = el('div');
    noteBody.appendChild(el('h3', 'note-card__title', 'Видео приходит только в чат с ботом'));
    noteBody.appendChild(
      el(
        'p',
        'note-card__text',
        'В приложении нет плеера и ссылок на файлы. Нажмите «📨 Отправить видео в чат» в карточке нарезки — бот сразу пришлёт ролик в ваш личный чат. Там его удобно посмотреть и переслать.'
      )
    );
    note.appendChild(noteBody);
    list.appendChild(note);

    // 3. Конвейер
    const pipeline = markEnter(el('section', 'card block'), index++, animate);
    pipeline.appendChild(el('h3', 'block__title', 'Конвейер'));
    const grid = el('div', 'info-grid');
    grid.appendChild(infoTile(stats.streams_total, 'Проверено стримов'));
    grid.appendChild(infoTile(stats.moments_total, 'Найдено моментов'));
    grid.appendChild(infoTile(stats.clips_approved, 'Нарезок одобрено'));
    grid.appendChild(infoTile(stats.clips_rejected, 'Нарезок отклонено'));
    grid.appendChild(infoTile(stats.clips_failed, 'Ошибок сборки'));
    grid.appendChild(infoTile(stats.avg_processing_label, 'Средняя сборка'));
    pipeline.appendChild(grid);
    list.appendChild(pipeline);

    // 4. Подключения платформ
    const conns = markEnter(el('section', 'card block'), index++, animate);
    conns.appendChild(el('h3', 'block__title', 'Подключения платформ'));
    const connList = el('div', 'conn-list');
    (data.connections || []).forEach((connection) => {
      const row = el('div', 'conn');
      const label = el('span', 'conn__label');
      label.appendChild(el('span', 'conn__dot' + (connection.configured ? '' : ' is-off')));
      label.appendChild(el('span', '', connection.label));
      row.appendChild(label);
      row.appendChild(el('span', 'conn__state' + (connection.configured ? ' is-on' : ''), connection.configured ? 'настроено' : 'не настроено'));
      connList.appendChild(row);
    });
    conns.appendChild(connList);
    list.appendChild(conns);

    // 5. Настройки
    if (Array.isArray(data.settings) && data.settings.length > 0) {
      const settingsBlock = markEnter(el('section', 'card block'), index++, animate);
      settingsBlock.appendChild(el('h3', 'block__title', 'Текущие настройки'));
      const cloud = el('div', 'settings-cloud');
      data.settings.forEach((item) => cloud.appendChild(el('span', 'setting-pill', item.label)));
      settingsBlock.appendChild(cloud);
      list.appendChild(settingsBlock);
    }

    // 6. Памятка
    const stepsBlock = markEnter(el('section', 'card block'), index++, animate);
    stepsBlock.appendChild(el('h3', 'block__title', 'Как получить видео'));
    const steps = el('ol', 'steps');
    const step1 = el('li');
    step1.appendChild(document.createTextNode('Откройте вкладку '));
    step1.appendChild(el('strong', '', '«Нарезки»'));
    step1.appendChild(document.createTextNode(' и выберите ролик с готовым видео.'));
    const step2 = el('li');
    step2.appendChild(document.createTextNode('Нажмите '));
    step2.appendChild(el('strong', '', '«📨 Отправить видео в чат»'));
    step2.appendChild(document.createTextNode(' — бот пришлёт файл в личный чат.'));
    const step3 = el('li');
    step3.appendChild(document.createTextNode('Одобрите нарезку здесь или в чате. Публикация — только после отдельного подтверждения.'));
    steps.appendChild(step1);
    steps.appendChild(step2);
    steps.appendChild(step3);
    stepsBlock.appendChild(steps);
    list.appendChild(stepsBlock);
  }

  // ------------------------------------------------------------------
  // Вкладки и общая отрисовка
  // ------------------------------------------------------------------

  function syncTabs() {
    document.querySelectorAll('.tab').forEach((tab) => {
      const active = tab.dataset.tab === state.tab;
      tab.classList.toggle('is-active', active);
      tab.setAttribute('aria-selected', active ? 'true' : 'false');
    });
    document.querySelectorAll('.panel').forEach((panel) => {
      const active = panel.dataset.panel === state.tab;
      panel.classList.toggle('is-active', active);
      panel.hidden = !active;
    });
  }

  function renderActivePanel(animate) {
    if (!state.data) return;
    if (state.tab === 'clips') renderClips(animate);
    else if (state.tab === 'streamers') renderStreamers(animate);
    else if (state.tab === 'publications') renderPublications(animate);
    else if (state.tab === 'system') renderSystem(animate);
  }

  function renderAll(options = {}) {
    if (!state.data) return;
    const animate = options.animate !== false;
    renderViewer();
    renderHero(animate);
    renderBadges();
    renderClips(animate);
    renderStreamers(animate);
    renderPublications(animate);
    renderSystem(animate);
    renderUpdated();
    syncTabs();
  }

  function switchTab(tab) {
    if (!tab || tab === state.tab) return;
    state.tab = tab;
    state.confirming = null;
    syncTabs();
    renderActivePanel(true);
  }

  // ------------------------------------------------------------------
  // Действия
  // ------------------------------------------------------------------

  function setButtonBusy(button, action, busy) {
    if (!button) return;
    if (busy) {
      button.disabled = true;
      button.replaceChildren(spinner(), el('span', '', ACTION_BUSY_LABELS[action] || 'Подождите…'));
    } else {
      button.disabled = false;
    }
  }

  async function runClipAction(action, clipId, button) {
    const key = `${action}:${clipId}`;
    const pathSuffix = ACTION_PATHS[action];
    if (!pathSuffix || state.busy.has(key)) return;
    state.confirming = null;
    state.busy.add(key);
    setButtonBusy(button, action, true);
    try {
      const result = await api(`/api/miniapp/clips/${clipId}/${pathSuffix}`, { method: 'POST' });
      if (result.state) state.data = result.state;
      state.busy.delete(key);
      state.animateNext = false;
      renderAll({ animate: false });
      showToast(result.message || 'Готово', 'ok');
    } catch (error) {
      state.busy.delete(key);
      if (error.status === 401 || error.status === 403) {
        showGate({ message: error.message });
        return;
      }
      setButtonBusy(button, action, false);
      renderActivePanel(false);
      showToast(error.message || 'Не удалось выполнить действие', 'error');
    }
  }

  async function setSystemRunning(running) {
    if (!state.data || state.busy.has('system')) return;
    state.busy.add('system');
    renderHero(false);
    renderSystem(false);
    try {
      const result = await api(`/api/miniapp/system/${running ? 'resume' : 'pause'}`, { method: 'POST' });
      if (result.state) state.data = result.state;
      state.busy.delete('system');
      renderAll({ animate: false });
      showToast(result.message || 'Готово', 'ok');
    } catch (error) {
      state.busy.delete('system');
      if (error.status === 401 || error.status === 403) {
        showGate({ message: error.message });
        return;
      }
      renderHero(false);
      renderSystem(false);
      showToast(error.message || 'Не удалось изменить состояние системы', 'error');
    }
  }

  async function setTracking(input) {
    const id = Number(input.dataset.tracking);
    const enabled = input.checked;
    const key = `track:${id}`;
    if (!id || state.busy.has(key)) return;
    state.busy.add(key);
    input.disabled = true;
    try {
      const result = await api(`/api/miniapp/streamers/${id}/tracking`, {
        method: 'POST',
        body: { enabled },
      });
      if (result.state) state.data = result.state;
      state.busy.delete(key);
      renderAll({ animate: false });
      showToast(result.message || 'Сохранено', 'ok');
    } catch (error) {
      state.busy.delete(key);
      input.checked = !enabled;
      input.disabled = false;
      if (error.status === 401 || error.status === 403) {
        showGate({ message: error.message });
        return;
      }
      renderStreamers(false);
      showToast(error.message || 'Не удалось изменить отслеживание', 'error');
    }
  }

  // ------------------------------------------------------------------
  // События
  // ------------------------------------------------------------------

  function bindEvents() {
    els.refreshBtn.addEventListener('click', () => refresh({ manual: true }));
    els.retryBtn.addEventListener('click', () => refresh({ manual: true }));

    document.querySelectorAll('.tab').forEach((tab) => {
      tab.addEventListener('click', () => switchTab(tab.dataset.tab));
    });

    els.clipFilters.addEventListener('click', (event) => {
      const chip = event.target.closest('.chip[data-filter]');
      if (!chip) return;
      state.filter = chip.dataset.filter || 'all';
      state.confirming = null;
      renderClips(true);
    });

    els.clipsList.addEventListener('click', (event) => {
      const button = event.target.closest('button[data-action]');
      if (!button || button.disabled) return;
      const action = button.dataset.action;
      const clipId = Number(button.dataset.id);
      if (!action || !clipId) return;
      if (action === 'reject') {
        const key = `reject:${clipId}`;
        if (state.confirming !== key) {
          state.confirming = key;
          button.classList.add('is-confirming');
          button.textContent = 'Точно отклонить?';
          if (confirmTimer) clearTimeout(confirmTimer);
          confirmTimer = setTimeout(() => {
            if (state.confirming === key) state.confirming = null;
            if (button.isConnected) {
              button.classList.remove('is-confirming');
              button.textContent = '❌ Отклонить';
            }
          }, 3500);
          return;
        }
      }
      runClipAction(action, clipId, button);
    });

    els.streamersList.addEventListener('change', (event) => {
      const input = event.target.closest('input[data-tracking]');
      if (input) setTracking(input);
    });

    els.systemList.addEventListener('click', (event) => {
      const button = event.target.closest('button[data-system-action]');
      if (!button || button.disabled) return;
      setSystemRunning(button.dataset.systemAction === 'resume');
    });

    els.quickToggle.addEventListener('click', () => {
      if (!state.data || state.busy.has('system')) return;
      setSystemRunning(!state.data.system.is_running);
    });

    document.addEventListener('visibilitychange', () => {
      if (document.hidden || !initData || !state.data || state.loading || state.busy.size > 0) return;
      refresh({ silent: true });
    });
  }

  function cacheEls() {
    els.main = $('main');
    els.loading = $('loading');
    els.gate = $('gate');
    els.gateTitle = $('gateTitle');
    els.gateText = $('gateText');
    els.gateSteps = $('gateSteps');
    els.errorBanner = $('errorBanner');
    els.errorText = $('errorText');
    els.retryBtn = $('retryBtn');
    els.refreshBtn = $('refreshBtn');
    els.viewerLine = $('viewerLine');
    els.greeting = $('greeting');
    els.quickToggle = $('quickToggle');
    els.quickToggleLabel = $('quickToggleLabel');
    els.systemNote = $('systemNote');
    els.statsGrid = $('statsGrid');
    els.clipFilters = $('clipFilters');
    els.clipsList = $('clipsList');
    els.streamersList = $('streamersList');
    els.accountsList = $('accountsList');
    els.publicationsList = $('publicationsList');
    els.systemList = $('systemList');
    els.tabClipsBadge = $('tabClipsBadge');
    els.tabStreamersBadge = $('tabStreamersBadge');
    els.tabPubsBadge = $('tabPubsBadge');
    els.updatedAt = $('updatedAt');
    els.toast = $('toast');
    els.toastIcon = $('toastIcon');
    els.toastText = $('toastText');
  }

  function init() {
    cacheEls();
    applyTheme();
    setupTelegram();
    bindEvents();
    if (!initData) {
      showGate({});
      return;
    }
    refresh({ initial: true });
    startAutoRefresh();
  }

  if (document.readyState === 'loading') {
    document.addEventListener('DOMContentLoaded', init);
  } else {
    init();
  }
})();
