/**
 * Social Media Manager - Dashboard Application
 */

const BASE_PATH = window.location.pathname.startsWith('/social-admin-v2') ? '/social-admin-v2' : '';
const API_BASE = `${BASE_PATH}/api`;
let TOKEN = '';
let accounts = [];
let currentAccountId = null;
let currentTab = 'queue';
let currentView = 'account'; // 'account' or 'films'
let publishPollTimer = null;
const PAGE_SIZE = 30;

// Lazy-load video thumbnails when they scroll into view
const thumbObserver = new IntersectionObserver((entries) => {
    for (const e of entries) {
        if (e.isIntersecting) {
            const el = e.target;
            const src = el.dataset.src;
            if (src) { el.src = src; el.removeAttribute('data-src'); }
            thumbObserver.unobserve(el);
        }
    }
}, { rootMargin: '200px' });

// ── API Helpers ─────────────────────────────────────────────────────

async function api(method, path, body = null, isFormData = false) {
    const opts = {
        method,
        headers: { 'Authorization': `Bearer ${TOKEN}` },
    };
    if (body && !isFormData) {
        opts.headers['Content-Type'] = 'application/json';
        opts.body = JSON.stringify(body);
    } else if (body && isFormData) {
        opts.body = body;
    }
    const resp = await fetch(`${API_BASE}${path}`, opts);
    if (resp.status === 401) {
        showLogin();
        throw new Error('Unauthorized');
    }
    const rawText = await resp.text();
    let data = {};
    if (rawText) {
        try {
            data = JSON.parse(rawText);
        } catch {
            if (!resp.ok) throw new Error(`HTTP ${resp.status}: ${resp.statusText || 'API Error'}`);
            throw new Error('Invalid JSON response');
        }
    }
    if (!resp.ok) {
        const detail = Array.isArray(data.detail)
            ? data.detail.map(d => d.msg || JSON.stringify(d)).join('; ')
            : (data.detail || data.error || `HTTP ${resp.status}`);
        throw new Error(detail);
    }
    return data;
}

function videoUrl(accountId, subdir, filename) {
    return `${API_BASE}/video-file/${accountId}/${subdir}/${encodeURIComponent(filename)}?token=${encodeURIComponent(TOKEN)}`;
}

// ── Toast ───────────────────────────────────────────────────────────

function toast(msg, type = 'info') {
    const container = document.getElementById('toasts');
    const el = document.createElement('div');
    el.className = `toast ${type}`;
    const icons = { success: '\u2713', error: '\u2717', info: '\u2139' };
    const iconSpan = document.createElement('span');
    iconSpan.textContent = icons[type] || '';
    const msgSpan = document.createElement('span');
    msgSpan.textContent = String(msg ?? '');
    el.appendChild(iconSpan);
    el.appendChild(msgSpan);
    container.appendChild(el);
    setTimeout(() => el.remove(), 4000);
}

function toggleMobileSidebar() {
    document.getElementById('sidebar')?.classList.toggle('open');
}

function closeMobileSidebar() {
    document.getElementById('sidebar')?.classList.remove('open');
}

function doLogout() {
    if (publishPollTimer) {
        clearInterval(publishPollTimer);
        publishPollTimer = null;
    }
    closeMobileSidebar();
    showLogin();
}

// ── Login ───────────────────────────────────────────────────────────

function showLogin() {
    document.getElementById('login-screen').style.display = 'flex';
    document.getElementById('app').style.display = 'none';
    TOKEN = '';
    localStorage.removeItem('smm_token');
}

function showApp() {
    document.getElementById('login-screen').style.display = 'none';
    document.getElementById('app').style.display = 'grid';
}

async function doLogin() {
    const input = document.getElementById('login-password');
    const err = document.getElementById('login-error');
    const password = input.value.trim();
    if (!password) { err.textContent = 'Podaj has\u0142o'; err.style.display = 'block'; return; }
    try {
        const resp = await fetch(`${API_BASE}/login`, {
            method: 'POST',
            headers: { 'Content-Type': 'application/json' },
            body: JSON.stringify({ password }),
        });
        const rawText = await resp.text();
        let data = {};
        try { data = rawText ? JSON.parse(rawText) : {}; } catch {}
        if (!resp.ok) {
            err.textContent = data.detail || 'Nieprawid\u0142owe has\u0142o';
            err.style.display = 'block';
            return;
        }
        TOKEN = data.token;
        localStorage.setItem('smm_token', TOKEN);
        err.style.display = 'none';
        showApp();
        loadAccounts();
    } catch (e) {
        err.textContent = 'B\u0142\u0105d po\u0142\u0105czenia';
        err.style.display = 'block';
    }
}

// ── Accounts ────────────────────────────────────────────────────────

async function loadAccounts() {
    try {
        accounts = await api('GET', '/accounts');
        renderSidebar();
        if (accounts.length > 0 && !currentAccountId) {
            selectAccount(accounts[0].id);
        } else if (currentAccountId) {
            selectAccount(currentAccountId);
        } else {
            renderNoAccount();
        }
    } catch (e) {
        toast('B\u0142\u0105d \u0142adowania kont: ' + e.message, 'error');
    }
}

const ACCOUNT_TYPE_META = {
    instagram_facebook: { label: 'Instagram + Facebook', shortTag: 'IG+FB', cls: 'igfb', syncLabel: 'Instagrama i Facebooka' },
    youtube: { label: 'YouTube', shortTag: 'YT', cls: 'yt', syncLabel: 'YouTube' },
    tiktok: { label: 'TikTok', shortTag: 'TT', cls: 'tt', syncLabel: 'TikToka' },
    linkedin: { label: 'LinkedIn', shortTag: 'LI', cls: 'li', syncLabel: 'LinkedIn' },
    x: { label: 'X (Twitter)', shortTag: 'X', cls: 'x', syncLabel: 'X (Twitter)' },
};

function renderSidebarSection(title, list, emptyLabel, renderItem) {
    let html = `<div class="sidebar-section">
        <div class="sidebar-section-title">${title}</div>`;
    if (list.length === 0) {
        html += `<div class="sidebar-item" style="color:var(--text-muted);font-size:12px;cursor:default">${emptyLabel}</div>`;
    } else {
        for (const acc of list) {
            html += renderItem(acc);
        }
    }
    html += '</div>';
    return html;
}

function renderSidebarItem(acc, iconHtml, metaHtml, warn = false) {
    const queueCount = acc.stats?.queued || 0;
    return `<div class="sidebar-item ${acc.id === currentAccountId ? 'active' : ''}"
                 onclick="selectAccount(${acc.id})">
        <div class="sidebar-item-icon">${iconHtml}</div>
        <div class="sidebar-item-info">
            <div class="sidebar-item-name">${esc(acc.name)}</div>
            <div class="sidebar-item-meta" ${warn ? 'style="color:var(--yellow)"' : ''}>${metaHtml}</div>
        </div>
        ${queueCount > 0 ? `<span class="sidebar-item-badge">${queueCount}</span>` : ''}
    </div>`;
}

function renderSidebar() {
    const igFbAccounts = accounts.filter(a => a.type === 'instagram_facebook');
    const ytAccounts = accounts.filter(a => a.type === 'youtube');
    const ttAccounts = accounts.filter(a => a.type === 'tiktok');
    const liAccounts = accounts.filter(a => a.type === 'linkedin');
    const xAccounts = accounts.filter(a => a.type === 'x');

    let html = '';

    html += renderSidebarSection('Instagram + Facebook', igFbAccounts, 'Brak kont IG+FB', acc => {
        const hasToken = acc.fb_access_token === '***configured***';
        const pic = safeUrl(acc.ig_profile_pic);
        const icon = pic ? `<img src="${esc(pic)}" alt="">` : esc((acc.name || '?').charAt(0).toUpperCase());
        const meta = acc.ig_username
            ? '@' + esc(acc.ig_username)
            : (hasToken ? 'Po\u0142\u0105czono' : '\u26a0 Brak tokena');
        return renderSidebarItem(acc, icon, meta, !hasToken && !acc.ig_username);
    });

    html += renderSidebarSection('YouTube', ytAccounts, 'Brak kont YouTube', acc => {
        const hasToken = acc.yt_refresh_token === '***configured***';
        const pic = safeUrl(acc.yt_channel_pic);
        const icon = pic ? `<img src="${esc(pic)}" alt="">` : '\u25B6';
        const meta = esc(acc.yt_channel_name || (hasToken ? 'Po\u0142\u0105czono' : 'Nie po\u0142\u0105czono'));
        return renderSidebarItem(acc, icon, meta, !hasToken && !acc.yt_channel_name);
    });

    html += renderSidebarSection('TikTok', ttAccounts, 'Brak kont TikTok', acc => {
        const hasToken = acc.tt_access_token === '***configured***' || acc.tt_refresh_token === '***configured***';
        const pic = safeUrl(acc.tt_avatar_url);
        const icon = pic ? `<img src="${esc(pic)}" alt="">` : '\u266A';
        const meta = acc.tt_username
            ? '@' + esc(acc.tt_username)
            : esc(acc.tt_display_name || (hasToken ? 'Po\u0142\u0105czono' : 'Nie po\u0142\u0105czono'));
        return renderSidebarItem(acc, icon, meta, !hasToken && !acc.tt_username);
    });

    html += renderSidebarSection('LinkedIn', liAccounts, 'Brak kont LinkedIn', acc => {
        const hasToken = acc.li_access_token === '***configured***' || acc.li_refresh_token === '***configured***';
        const pic = safeUrl(acc.li_profile_pic);
        const icon = pic ? `<img src="${esc(pic)}" alt="">` : 'in';
        const meta = esc(acc.li_display_name || (acc.li_organization_urn ? 'Strona firmowa' : (hasToken ? 'Po\u0142\u0105czono' : 'Nie po\u0142\u0105czono')));
        return renderSidebarItem(acc, icon, meta, !hasToken && !acc.li_display_name);
    });

    html += renderSidebarSection('X (Twitter)', xAccounts, 'Brak kont X', acc => {
        const hasToken = acc.x_access_token === '***configured***' || acc.x_refresh_token === '***configured***';
        const pic = safeUrl(acc.x_profile_pic);
        const icon = pic ? `<img src="${esc(pic)}" alt="">` : '\uD835\uDD4F';
        const meta = acc.x_username
            ? '@' + esc(acc.x_username)
            : esc(acc.x_display_name || (hasToken ? 'Po\u0142\u0105czono' : 'Nie po\u0142\u0105czono'));
        return renderSidebarItem(acc, icon, meta, !hasToken && !acc.x_username);
    });

    // Films section
    html += `<div class="sidebar-section">
        <div class="sidebar-section-title">Filmy</div>
        <div class="sidebar-item ${currentView === 'films' ? 'active' : ''}"
             onclick="selectFilms()">
            <div class="sidebar-item-icon">\u{1F3AC}</div>
            <div class="sidebar-item-info">
                <div class="sidebar-item-name">Filmy</div>
                <div class="sidebar-item-meta">D\u0142ugie filmy poziome</div>
            </div>
        </div>
    </div>`;

    document.getElementById('sidebar-accounts').innerHTML = html;
}

function renderNoAccount() {
    document.getElementById('main-content').innerHTML = `
        <div class="no-account-view">
            <div>
                <h2>Social Media Manager</h2>
                <p>Dodaj konto aby rozpocz\u0105\u0107</p>
                <br>
                <button class="btn btn-primary" onclick="showAddAccountModal()">+ Dodaj konto</button>
            </div>
        </div>`;
}

async function selectAccount(id) {
    const changedAccount = currentAccountId !== id;
    currentAccountId = id;
    currentView = 'account';
    if (changedAccount) {
        publishedFilter = 'all';
    }
    closeMobileSidebar();
    renderSidebar();
    const acc = accounts.find(a => a.id === id);
    if (!acc) return;

    if (acc.type !== 'instagram_facebook' && currentTab === 'stories') {
        currentTab = 'queue';
    }
    await renderAccountView(acc);
    switchTab(currentTab);
}

async function selectFilms() {
    currentView = 'films';
    currentAccountId = null;
    closeMobileSidebar();
    renderSidebar();
    await renderFilmsView();
}

async function renderAccountView(acc) {
    const t = acc.type;
    let statsRow = '';
    let avatar = '';
    let handle = '';

    if (t === 'youtube') {
        statsRow = `<div class="account-stat"><span class="account-stat-value">${fmtNum(acc.yt_subscribers)}</span><span class="account-stat-label">Sub</span></div>
            <div class="account-stat"><span class="account-stat-value">${fmtNum(acc.yt_video_count)}</span><span class="account-stat-label">Film\u00f3w</span></div>`;
        const ytPic = safeUrl(acc.yt_channel_pic);
        avatar = ytPic ? `<img src="${esc(ytPic)}" alt="">` : '\u25B6';
        handle = acc.yt_channel_name || '';
    } else if (t === 'tiktok') {
        statsRow = `<div class="account-stat"><span class="account-stat-value">${fmtNum(acc.tt_followers)}</span><span class="account-stat-label">Obserwuj\u0105cy</span></div>
            <div class="account-stat"><span class="account-stat-value">${fmtNum(acc.tt_video_count)}</span><span class="account-stat-label">Film\u00f3w</span></div>`;
        const ttPic = safeUrl(acc.tt_avatar_url);
        avatar = ttPic ? `<img src="${esc(ttPic)}" alt="">` : '\u266A';
        handle = (acc.tt_username ? `@${acc.tt_username}` : '')
            + (acc.tt_display_name && acc.tt_display_name !== acc.tt_username ? `${acc.tt_username ? ' \u2022 ' : ''}${acc.tt_display_name}` : '');
    } else if (t === 'linkedin') {
        statsRow = `<div class="account-stat"><span class="account-stat-value">${fmtNum(acc.li_followers)}</span><span class="account-stat-label">Obserwuj\u0105cy</span></div>`;
        const liPic = safeUrl(acc.li_profile_pic);
        avatar = liPic ? `<img src="${esc(liPic)}" alt="">` : 'in';
        const authorTag = acc.li_organization_urn ? `Strona firmowa (${acc.li_organization_urn})` : (acc.li_person_urn ? 'Profil osobisty' : '');
        handle = [acc.li_display_name || '', authorTag].filter(Boolean).join(' \u2022 ');
    } else if (t === 'x') {
        statsRow = `<div class="account-stat"><span class="account-stat-value">${fmtNum(acc.x_followers)}</span><span class="account-stat-label">Obserwuj\u0105cy</span></div>
            <div class="account-stat"><span class="account-stat-value">${fmtNum(acc.x_tweet_count)}</span><span class="account-stat-label">Post\u00f3w</span></div>`;
        const xPic = safeUrl(acc.x_profile_pic);
        avatar = xPic ? `<img src="${esc(xPic)}" alt="">` : '\uD835\uDD4F';
        handle = (acc.x_username ? `@${acc.x_username}` : '') + (acc.x_display_name ? `${acc.x_username ? ' \u2022 ' : ''}${acc.x_display_name}` : '');
    } else {
        statsRow = `<div class="account-stat"><span class="account-stat-value">${fmtNum(acc.ig_followers)}</span><span class="account-stat-label">IG</span></div>
            <div class="account-stat"><span class="account-stat-value">${fmtNum(acc.fb_followers)}</span><span class="account-stat-label">FB</span></div>
            <div class="account-stat"><span class="account-stat-value">${acc.ig_media_count || 0}</span><span class="account-stat-label">Post\u00f3w</span></div>`;
        const igPic = safeUrl(acc.ig_profile_pic);
        avatar = igPic ? `<img src="${esc(igPic)}" alt="">` : esc((acc.name || '?').charAt(0));
        handle = (acc.ig_username ? `@${acc.ig_username}` : '') + (acc.fb_page_name ? ` \u2022 ${acc.fb_page_name}` : '');
    }

    const stats = acc.stats || {};

    // Fetch comment stats for badge
    let cStats = {};
    try { cStats = await api('GET', `/accounts/${acc.id}/comments/stats`); } catch(e) {}
    const cBadge = cStats.no_reply ? `<span class="tab-badge">${cStats.no_reply}</span>` : '';

    const storiesTab = t === 'instagram_facebook'
        ? `<div class="tab" data-tab="stories" onclick="switchTab('stories')">Relacje</div>`
        : '';

    const tabsHtml = `<div class="tab active" data-tab="queue" onclick="switchTab('queue')">Kolejka<span class="tab-badge">${stats.queued || 0}</span></div>
        <div class="tab" data-tab="published" onclick="switchTab('published')">Opublikowane<span class="tab-badge">${stats.published || 0}</span></div>
        <div class="tab" data-tab="comments" onclick="switchTab('comments')">Komentarze${cBadge}</div>
        ${storiesTab}
        <div class="tab" data-tab="upload" onclick="switchTab('upload')">Upload</div>
        <div class="tab" data-tab="schedule" onclick="switchTab('schedule')">Harmonogram</div>
        <div class="tab" data-tab="logs" onclick="switchTab('logs')">Logi</div>
        <div class="tab" data-tab="settings" onclick="switchTab('settings')">Ustawienia</div>`;

    document.getElementById('main-content').innerHTML = `
        <div class="account-header">
            <div class="account-avatar">${avatar}</div>
            <div class="account-info">
                <div class="account-name">${esc(acc.name)}</div>
                <div class="account-handle">${esc(handle)}</div>
                <div class="account-stats-row">
                    ${statsRow}
                    <div class="account-stat"><span class="account-stat-value">${stats.queued || 0}</span><span class="account-stat-label">W kolejce</span></div>
                    <div class="account-stat"><span class="account-stat-value">${stats.published_today || 0}</span><span class="account-stat-label">Dzi\u015b</span></div>
                    ${stats.failed ? `<div class="account-stat"><span class="account-stat-value" style="color:var(--red)">${stats.failed}</span><span class="account-stat-label">B\u0142\u0119dy</span></div>` : ''}
                </div>
            </div>
            <div class="account-actions">
                <button class="btn" onclick="refreshAccount(${acc.id})">Od\u015bwie\u017c</button>
                <button class="btn btn-danger btn-sm" onclick="confirmDeleteAccount(${acc.id})">Usu\u0144</button>
            </div>
        </div>
        <div class="tabs" id="tabs-bar">${tabsHtml}</div>
        <div id="tab-content-area"></div>`;
}

// ── Tabs ────────────────────────────────────────────────────────────

async function switchTab(tab) {
    currentTab = tab;
    // Update tab bar active states
    document.querySelectorAll('.tab').forEach(t => {
        t.classList.toggle('active', t.dataset.tab === tab);
    });

    const area = document.getElementById('tab-content-area');
    if (!area) return;

    switch (tab) {
        case 'queue': await renderQueue(area); break;
        case 'published': await renderPublished(area); break;
        case 'stories': await renderStories(area); break;
        case 'comments': await renderComments(area); break;
        case 'upload': renderUpload(area); break;
        case 'schedule': await renderSchedule(area); break;
        case 'logs': await renderLogs(area); break;
        case 'settings': renderSettings(area); break;
    }
}

// ── Queue Tab ───────────────────────────────────────────────────────

let _queueVideos = [];
let _queueShown = 0;
let queueSort = 'position'; // 'position', 'latest'

function buildQueueCard(v, i, total, acc) {
    const thumb = videoUrl(v.account_id, 'queue', v.filename);
    const typeLabel = { reel: 'Reel', story: 'Story', short: 'Short', video: 'Film' }[v.video_type] || v.video_type;
    const caption = v.caption || v.title || v.filename;
    const size = v.file_size ? fmtSize(v.file_size) : '';
    const estDate = v.estimated_publish_at ? fmtDateFull(v.estimated_publish_at) : '';
    let platformBadges = '';
    const accType = acc?.type || 'instagram_facebook';
    if (accType === 'instagram_facebook') {
        const igOn = v.target_ig !== 0;
        const fbOn = v.target_fb !== 0;
        const trialOn = v.is_trial === 1 || (v.is_trial === null && acc?.ig_trial_reels);
        platformBadges = `<span class="platform-badge ig clickable ${igOn ? '' : 'off'}" onclick="togglePlatform(event, ${v.id}, 'target_ig', ${igOn ? 'false' : 'true'})" title="Kliknij aby ${igOn ? 'wy\u0142\u0105czy\u0107' : 'w\u0142\u0105czy\u0107'} Instagram">IG</span>`
            + `<span class="platform-badge fb clickable ${fbOn ? '' : 'off'}" onclick="togglePlatform(event, ${v.id}, 'target_fb', ${fbOn ? 'false' : 'true'})" title="Kliknij aby ${fbOn ? 'wy\u0142\u0105czy\u0107' : 'w\u0142\u0105czy\u0107'} Facebook">FB</span>`
            + (trialOn ? `<span class="platform-badge trial" title="Rolka pr\u00f3bna (Trial Reel)">T</span>` : '');
    } else if (accType === 'youtube') {
        platformBadges = `<span class="platform-badge yt">YT</span>`;
    } else if (accType === 'tiktok') {
        platformBadges = `<span class="platform-badge tt">TT</span>`;
    } else if (accType === 'linkedin') {
        platformBadges = `<span class="platform-badge li">LI</span>`;
    } else if (accType === 'x') {
        platformBadges = `<span class="platform-badge x">X</span>`;
    }
    const filmBadge = v.source_film_id
        ? `<span class="platform-badge film-link" title="Powi\u0105zana z d\u0142ugim filmem (komentarz po publikacji FB)">\u{1F3AC} film${v.fb_comment_text ? ' \u2713' : ' \u2014 brak komentarza'}</span>`
        : '';
    const isSorted = queueSort !== 'position';
    const displayPos = isSorted ? ((v.queue_position ?? i) + 1) : i + 1;
    return `<div class="video-card" draggable="${!isSorted}" data-id="${v.id}"
                ondragstart="${!isSorted ? 'dragStart(event)' : ''}" ondragover="${!isSorted ? 'dragOver(event)' : ''}"
                ondrop="${!isSorted ? 'drop(event)' : ''}" ondragend="${!isSorted ? 'dragEnd(event)' : ''}" ondragleave="${!isSorted ? 'dragLeave(event)' : ''}">
        <div class="video-position">
            <input type="number" class="pos-input" value="${displayPos}" min="1" max="${total}"
                   title="Wpisz numer pozycji"
                   onkeydown="if(event.key==='Enter'){this.blur()}"
                   onblur="if(this.value!==this.dataset.orig){this.dataset.orig=this.value;moveVideoToPos(${v.id},this.value,${total})}"
                   data-orig="${displayPos}">
        </div>
        <div class="video-thumbnail">
            <video data-src="${esc(thumb)}#t=0.5" preload="none" muted
                   onclick="if(!this.src||this.src===location.href){this.src=this.dataset.src}this.paused?this.play():this.pause()"></video>
        </div>
        <div class="video-info">
            <div class="video-title">${esc(v.title || v.filename)}</div>
            <div class="video-caption-preview">${esc(caption).substring(0, 120)}</div>
            <div class="video-meta">
                <span class="status-badge queued">${esc(typeLabel)}</span>
                ${platformBadges}
                ${filmBadge}
                <span>${size}</span>
                ${estDate ? `<span class="est-date" title="Planowana publikacja">\u{1F4C5} ${estDate}</span>` : ''}
            </div>
        </div>
        <div class="video-actions">
            <button class="btn btn-sm" data-url="${esc(thumb)}" onclick="window.open(this.dataset.url, '_blank', 'noopener,noreferrer')" title="Otw\u00f3rz wideo">\u25b6</button>
            <button class="btn btn-sm" onclick="showEditVideoModal(${v.id})">Edytuj</button>
            <button class="btn btn-success btn-sm" onclick="publishNow(${v.id})">Publikuj</button>
            <button class="btn btn-sm btn-icon" onclick="moveVideo(${v.id}, 'up', ${currentAccountId})" ${isSorted || i === 0 ? 'disabled' : ''}>\u2191</button>
            <button class="btn btn-sm btn-icon" onclick="moveVideo(${v.id}, 'down', ${currentAccountId})" ${isSorted || i === total - 1 ? 'disabled' : ''}>\u2193</button>
            <button class="btn btn-sm" onclick="showCopyDropdown(event, ${v.id})" title="Kopiuj do innego konta">\u29C9</button>
            <button class="btn btn-danger btn-sm" onclick="confirmDeleteVideo(${v.id})">\u2717</button>
        </div>
    </div>`;
}

function showMoreQueue() {
    const acc = accounts.find(a => a.id === currentAccountId);
    const list = document.getElementById('video-queue');
    const end = Math.min(_queueShown + PAGE_SIZE, _queueVideos.length);
    let html = '';
    for (let i = _queueShown; i < end; i++) {
        html += buildQueueCard(_queueVideos[i], i, _queueVideos.length, acc);
    }
    // Remove old "load more" button
    const oldBtn = document.getElementById('queue-load-more');
    if (oldBtn) oldBtn.remove();
    list.insertAdjacentHTML('beforeend', html);
    _queueShown = end;
    // Observe new thumbnails for lazy loading
    list.querySelectorAll('video[data-src]').forEach(v => thumbObserver.observe(v));
    // Add "load more" if needed
    if (_queueShown < _queueVideos.length) {
        list.insertAdjacentHTML('beforeend',
            `<div id="queue-load-more" class="load-more-bar">
                <button class="btn" onclick="showMoreQueue()">Poka\u017c wi\u0119cej (${_queueVideos.length - _queueShown} pozosta\u0142o)</button>
            </div>`);
    }
}

async function renderQueue(container) {
    try {
        _queueVideos = await api('GET', `/accounts/${currentAccountId}/videos?status=queued`);
        _queueShown = 0;
        if (_queueVideos.length === 0) {
            container.innerHTML = `<div class="tab-content active">
                <div class="empty-state">
                    <div class="empty-state-icon">\u{1F4F9}</div>
                    <div class="empty-state-text">Kolejka jest pusta</div>
                    <div class="empty-state-sub">Wgraj filmy w zak\u0142adce Upload</div>
                </div>
            </div>`;
            return;
        }

        applyQueueSort();
        container.innerHTML = `<div class="tab-content active">
            <div class="queue-header">
                <h3>Kolejka <span class="queue-count">(${_queueVideos.length} film\u00f3w)</span></h3>
                <select onchange="setQueueSort(this.value)" style="background:var(--bg-input);border:1px solid var(--border);color:var(--text);padding:4px 8px;font-size:12px;border-radius:var(--radius)">
                    <option value="position" ${queueSort === 'position' ? 'selected' : ''}>Kolejno\u015b\u0107</option>
                    <option value="latest" ${queueSort === 'latest' ? 'selected' : ''}>Najpó\u017aniej zaplanowane</option>
                </select>
            </div>
            <div class="video-list" id="video-queue"></div>
        </div>`;
        showMoreQueue();
    } catch (e) {
        container.innerHTML = `<div class="tab-content active"><p style="color:var(--red)">B\u0142\u0105d: ${esc(e.message)}</p></div>`;
    }
}

async function togglePlatform(event, videoId, field, value) {
    event.stopPropagation();
    const badge = event.target;
    try {
        await api('PUT', `/videos/${videoId}`, { [field]: value });
        // Toggle badge state in-place instead of re-rendering entire queue
        const newValue = (value === 'true' || value === true);
        badge.classList.toggle('off', !newValue);
        const label = field === 'target_ig' ? 'Instagram' : 'Facebook';
        const action = newValue ? 'wy\u0142\u0105czy\u0107' : 'w\u0142\u0105czy\u0107';
        badge.title = `Kliknij aby ${action} ${label}`;
        badge.setAttribute('onclick', `togglePlatform(event, ${videoId}, '${field}', ${!newValue})`);
        // Update cached data
        const cached = _queueVideos.find(v => v.id === videoId);
        if (cached) cached[field] = newValue ? 1 : 0;
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

// ── Published Tab ───────────────────────────────────────────────────

let publishedFilter = 'all'; // 'all', 'ig', 'fb', 'yt', 'tt', 'li', 'x'
let publishedSort = 'newest'; // 'newest', 'oldest'

let _publishedAll = [];
let _publishedShown = 0;

function buildPublishedCard(v) {
    const isFailed = v.status === 'failed';
    const platforms = [];
    const igHref = safeUrl(v.ig_permalink);
    const fbHref = safeUrl(v.fb_permalink);
    const ytHref = safeUrl(v.yt_url);
    const ttHref = safeUrl(v.tt_url);
    const liHref = safeUrl(v.li_url);
    const xHref = safeUrl(v.x_url);
    if (igHref || v.ig_media_id) platforms.push(`<a href="${esc(igHref || '#')}" target="_blank" rel="noopener noreferrer" class="platform-badge ig">IG</a>`);
    if (fbHref || v.fb_video_id) platforms.push(`<a href="${esc(fbHref || '#')}" target="_blank" rel="noopener noreferrer" class="platform-badge fb">FB</a>`);
    if (ytHref || v.yt_video_id) platforms.push(`<a href="${esc(ytHref || '#')}" target="_blank" rel="noopener noreferrer" class="platform-badge yt">YT</a>`);
    if (ttHref || v.tt_video_id || v.tt_publish_id) platforms.push(`<a href="${esc(ttHref || '#')}" target="_blank" rel="noopener noreferrer" class="platform-badge tt">TT</a>`);
    if (liHref || v.li_post_urn) platforms.push(`<a href="${esc(liHref || '#')}" target="_blank" rel="noopener noreferrer" class="platform-badge li">LI</a>`);
    if (xHref || v.x_tweet_id) platforms.push(`<a href="${esc(xHref || '#')}" target="_blank" rel="noopener noreferrer" class="platform-badge x">X</a>`);
    const dateStr = v.published_at ? fmtDate(v.published_at) : fmtDate(v.created_at);
    const thumbSrc = videoUrl(v.account_id, isFailed ? 'queue' : 'archive', v.filename) + '#t=0.5';
    return `<div class="published-card" style="${isFailed ? 'border-color:var(--red-dim)' : ''}">
        <div class="video-thumbnail">
            <video data-src="${esc(thumbSrc)}" preload="none" muted
                   onclick="if(!this.src||this.src===location.href){this.src=this.dataset.src}this.paused?this.play():this.pause()"
                   onerror="this.style.display='none'"></video>
        </div>
        <div class="video-info">
            <div class="video-title">${esc(v.yt_title || v.title || v.filename)}</div>
            <div class="video-caption-preview">${esc(v.caption || '').substring(0, 100)}</div>
            <div class="video-meta">
                <span class="status-badge ${v.status}">${v.status === 'failed' ? 'B\u0141\u0104D' : 'LIVE'}</span>
                <span>${dateStr}</span>
            </div>
            <div class="published-platforms" style="margin-top:4px">${platforms.join(' ')}</div>
            ${isFailed ? `<div style="color:var(--red);font-size:11px;margin-top:4px">${esc(v.error_message || '')}</div>` : ''}
        </div>
        <div class="video-actions">
            ${isFailed ? `<button class="btn btn-sm" onclick="retryVideo(${v.id})">Pon\u00f3w</button>` : ''}
            ${isFailed ? `<button class="btn btn-danger btn-sm" onclick="confirmDeleteVideo(${v.id})">\u2717</button>` : ''}
        </div>
    </div>`;
}

function showMorePublished() {
    const list = document.getElementById('published-list');
    const end = Math.min(_publishedShown + PAGE_SIZE, _publishedAll.length);
    let html = '';
    for (let i = _publishedShown; i < end; i++) {
        html += buildPublishedCard(_publishedAll[i]);
    }
    const oldBtn = document.getElementById('pub-load-more');
    if (oldBtn) oldBtn.remove();
    list.insertAdjacentHTML('beforeend', html);
    _publishedShown = end;
    list.querySelectorAll('video[data-src]').forEach(v => thumbObserver.observe(v));
    if (_publishedShown < _publishedAll.length) {
        list.insertAdjacentHTML('beforeend',
            `<div id="pub-load-more" class="load-more-bar">
                <button class="btn" onclick="showMorePublished()">Poka\u017c wi\u0119cej (${_publishedAll.length - _publishedShown} pozosta\u0142o)</button>
            </div>`);
    }
}

async function renderPublished(container) {
    try {
        const videos = await api('GET', `/accounts/${currentAccountId}/videos?status=published`);
        const failed = await api('GET', `/accounts/${currentAccountId}/videos?status=failed`);
        let all = [...failed, ...videos];
        const acc = accounts.find(a => a.id === currentAccountId);
        const accType = acc?.type || 'instagram_facebook';

        all.sort((a, b) => {
            const da = new Date(a.published_at || a.created_at || 0);
            const db2 = new Date(b.published_at || b.created_at || 0);
            return publishedSort === 'newest' ? db2 - da : da - db2;
        });

        if (publishedFilter === 'ig') all = all.filter(v => v.ig_media_id || v.ig_permalink);
        else if (publishedFilter === 'fb') all = all.filter(v => v.fb_video_id || v.fb_permalink);
        else if (publishedFilter === 'yt') all = all.filter(v => v.yt_video_id || v.yt_url);
        else if (publishedFilter === 'tt') all = all.filter(v => v.tt_video_id || v.tt_publish_id || v.tt_url);
        else if (publishedFilter === 'li') all = all.filter(v => v.li_post_urn || v.li_url);
        else if (publishedFilter === 'x') all = all.filter(v => v.x_tweet_id || v.x_url);

        if (videos.length === 0 && failed.length === 0) {
            container.innerHTML = `<div class="tab-content active">
                <div class="empty-state">
                    <div class="empty-state-icon">\u2713</div>
                    <div class="empty-state-text">Brak opublikowanych film\u00f3w</div>
                    <div class="empty-state-sub">Kliknij "Pobierz opublikowane filmy" w Ustawieniach</div>
                </div>
            </div>`;
            return;
        }

        _publishedAll = all;
        _publishedShown = 0;

        let filterButtons = `<button class="btn btn-sm ${publishedFilter === 'all' ? 'active' : ''}" onclick="setPublishedFilter('all')">Wszystkie (${videos.length + failed.length})</button>`;
        if (accType === 'instagram_facebook') {
            filterButtons += `<button class="btn btn-sm ${publishedFilter === 'ig' ? 'active' : ''}" onclick="setPublishedFilter('ig')">Instagram</button>
                <button class="btn btn-sm ${publishedFilter === 'fb' ? 'active' : ''}" onclick="setPublishedFilter('fb')">Facebook</button>`;
        } else if (accType === 'youtube') {
            filterButtons += `<button class="btn btn-sm ${publishedFilter === 'yt' ? 'active' : ''}" onclick="setPublishedFilter('yt')">YouTube</button>`;
        } else if (accType === 'tiktok') {
            filterButtons += `<button class="btn btn-sm ${publishedFilter === 'tt' ? 'active' : ''}" onclick="setPublishedFilter('tt')">TikTok</button>`;
        } else if (accType === 'linkedin') {
            filterButtons += `<button class="btn btn-sm ${publishedFilter === 'li' ? 'active' : ''}" onclick="setPublishedFilter('li')">LinkedIn</button>`;
        } else if (accType === 'x') {
            filterButtons += `<button class="btn btn-sm ${publishedFilter === 'x' ? 'active' : ''}" onclick="setPublishedFilter('x')">X</button>`;
        }

        container.innerHTML = `<div class="tab-content active">
            <div class="published-toolbar">
                <div class="published-filters">
                    ${filterButtons}
                </div>
                <div>
                    <select onchange="setPublishedSort(this.value)" style="background:var(--bg-input);border:1px solid var(--border);color:var(--text);padding:4px 8px;font-size:12px;border-radius:var(--radius)">
                        <option value="newest" ${publishedSort === 'newest' ? 'selected' : ''}>Najnowsze</option>
                        <option value="oldest" ${publishedSort === 'oldest' ? 'selected' : ''}>Najstarsze</option>
                    </select>
                </div>
            </div>
            <div class="video-list" id="published-list"></div>
        </div>`;
        showMorePublished();
    } catch (e) {
        container.innerHTML = `<div class="tab-content active"><p style="color:var(--red)">B\u0142\u0105d: ${esc(e.message)}</p></div>`;
    }
}

function applyQueueSort() {
    if (queueSort === 'latest') {
        _queueVideos.sort((a, b) => {
            const da = new Date(a.estimated_publish_at || 0);
            const db2 = new Date(b.estimated_publish_at || 0);
            return db2 - da;
        });
    } else {
        _queueVideos.sort((a, b) => (a.queue_position ?? 0) - (b.queue_position ?? 0));
    }
}

function setQueueSort(s) {
    queueSort = s;
    switchTab('queue');
}

function setPublishedFilter(f) {
    publishedFilter = f;
    switchTab('published');
}

function setPublishedSort(s) {
    publishedSort = s;
    switchTab('published');
}

// ── Stories Tab ──────────────────────────────────────────────────────

async function renderStories(container) {
    try {
        const videos = await api('GET', `/accounts/${currentAccountId}/videos?video_type=story`);
        const queued = videos.filter(v => v.status === 'queued');
        const published = videos.filter(v => v.status === 'published');

        let html = `<div class="tab-content active">
            <div class="queue-header">
                <h3>Relacje <span class="queue-count">(${queued.length} w kolejce, ${published.length} opublikowanych)</span></h3>
            </div>`;

        if (queued.length === 0 && published.length === 0) {
            html += `<div class="empty-state">
                <div class="empty-state-icon">\u{1F4F1}</div>
                <div class="empty-state-text">Brak relacji</div>
                <div class="empty-state-sub">Wgraj relacje w zak\u0142adce Upload (typ: Story)</div>
            </div>`;
        } else {
            html += '<div class="video-list">';
            for (const v of queued) {
                html += `<div class="video-card">
                    <div class="video-position">\u{1F4F1}</div>
                    <div class="video-thumbnail">
                        <video src="${videoUrl(v.account_id, 'queue', v.filename)}#t=0.5" preload="metadata" muted></video>
                    </div>
                    <div class="video-info">
                        <div class="video-title">${esc(v.title || v.filename)}</div>
                        <div class="video-meta">
                            <span class="platform-badge story">STORY</span>
                            <span class="status-badge queued">QUEUED</span>
                        </div>
                    </div>
                    <div class="video-actions">
                        <button class="btn btn-success btn-sm" onclick="publishNow(${v.id})">Publikuj</button>
                        <button class="btn btn-danger btn-sm" onclick="confirmDeleteVideo(${v.id})">\u2717</button>
                    </div>
                </div>`;
            }
            html += '</div>';
        }
        html += '</div>';
        container.innerHTML = html;
    } catch (e) {
        container.innerHTML = `<div class="tab-content active"><p style="color:var(--red)">B\u0142\u0105d: ${esc(e.message)}</p></div>`;
    }
}

// ── Upload Tab ──────────────────────────────────────────────────────

function renderUpload(container) {
    const acc = accounts.find(a => a.id === currentAccountId);
    const accType = acc?.type || 'instagram_facebook';

    let typeOptions = '';
    let extraFields = '';
    if (accType === 'youtube') {
        typeOptions = `<option value="short">Short</option><option value="video">Film</option>`;
        extraFields = `
        <div class="form-group">
            <label>Tytu\u0142 YouTube</label>
            <input type="text" id="upload-yt-title" placeholder="Tytu\u0142 filmu">
        </div>
        <div class="form-group">
            <label>Opis YouTube</label>
            <textarea id="upload-yt-desc" rows="4" placeholder="Opis filmu"></textarea>
        </div>
        <div class="form-group">
            <label>Tagi (oddzielone przecinkami)</label>
            <input type="text" id="upload-yt-tags" placeholder="historia, edukacja, Polska">
        </div>
        <div class="form-group">
            <label>Prywatno\u015b\u0107</label>
            <select id="upload-yt-privacy">
                <option value="public">Publiczny</option>
                <option value="unlisted">Niepubliczny</option>
                <option value="private">Prywatny</option>
            </select>
        </div>`;
    } else if (accType === 'tiktok') {
        typeOptions = `<option value="video">Film (TikTok)</option><option value="short">Short</option>`;
        extraFields = `
        <div class="form-group">
            <label>Opis TikTok (caption + hashtagi)</label>
            <textarea id="upload-caption" rows="4" placeholder="Opis do filmu na TikToku..." maxlength="2200" data-max="2200"></textarea>
            <div class="char-count" id="upload-char-count">0 / 2200</div>
        </div>
        <div class="form-group">
            <label>Prywatno\u015b\u0107 TikTok</label>
            <select id="upload-tt-privacy">
                <option value="">Domy\u015blne konta (${esc(acc?.tt_privacy_level || 'PUBLIC_TO_EVERYONE')})</option>
                <option value="PUBLIC_TO_EVERYONE">Publiczny (PUBLIC_TO_EVERYONE)</option>
                <option value="MUTUAL_FOLLOW_FRIENDS">Znajomi (MUTUAL_FOLLOW_FRIENDS)</option>
                <option value="FOLLOWER_OF_CREATOR">Obserwuj\u0105cy (FOLLOWER_OF_CREATOR)</option>
                <option value="SELF_ONLY">Tylko ja (SELF_ONLY)</option>
            </select>
        </div>`;
    } else if (accType === 'linkedin') {
        typeOptions = `<option value="video">Film (LinkedIn)</option>`;
        extraFields = `
        <div class="form-group">
            <label>Tre\u015b\u0107 posta LinkedIn</label>
            <textarea id="upload-caption" rows="5" placeholder="Tre\u015b\u0107 posta na LinkedIn..." maxlength="3000" data-max="3000"></textarea>
            <div class="char-count" id="upload-char-count">0 / 3000</div>
        </div>`;
    } else if (accType === 'x') {
        const xMax = acc?.x_long_posts ? 25000 : 280;
        typeOptions = `<option value="video">Film (X)</option>`;
        extraFields = `
        <div class="form-group">
            <label>Tre\u015b\u0107 posta X (Twitter)</label>
            <textarea id="upload-caption" rows="4" placeholder="Tre\u015b\u0107 posta na X..." maxlength="${xMax}" data-max="${xMax}"></textarea>
            <div class="char-count" id="upload-char-count">0 / ${xMax}</div>
        </div>`;
    } else {
        typeOptions = `<option value="reel">Reel</option><option value="story">Story</option>`;
        extraFields = `
        <div class="form-group">
            <label>Publikuj na</label>
            <div class="platform-toggles">
                <label class="platform-toggle">
                    <input type="checkbox" id="upload-target-ig" checked>
                    Instagram
                </label>
                <label class="platform-toggle">
                    <input type="checkbox" id="upload-target-fb" checked>
                    Facebook
                </label>
            </div>
        </div>
        <div class="form-group">
            <label>Opis Instagram (caption)</label>
            <textarea id="upload-caption" rows="4" placeholder="Opis do posta na IG..." maxlength="2200" data-max="2200"></textarea>
            <div class="char-count" id="upload-char-count">0 / 2200</div>
        </div>
        <div class="form-group">
            <label>Opis Facebook <span style="color:var(--text-muted)">(osobny, opcjonalnie)</span></label>
            <textarea id="upload-fb-title" rows="3" placeholder="Je\u015bli puste, u\u017cyje opisu z Instagrama..."></textarea>
        </div>`;
    }

    container.innerHTML = `<div class="tab-content active">
        <div class="upload-area" id="upload-drop-area"
             onclick="document.getElementById('upload-files').click()">
            <div class="upload-area-icon">\u2B06</div>
            <div class="upload-area-text">Kliknij lub przeci\u0105gnij pliki</div>
            <div class="upload-area-hint">MP4, MOV, AVI, MKV, WEBM \u2022 max 500MB per plik</div>
        </div>
        <input type="file" id="upload-files" multiple accept="video/*,.txt,.srt" style="display:none"
               onchange="handleFileSelect(this.files)">
        <div class="form-group">
            <label>Typ</label>
            <select id="upload-type">${typeOptions}</select>
        </div>
        ${extraFields}
        <div id="upload-file-list" class="upload-file-list"></div>
        <button class="btn btn-primary" id="upload-btn" onclick="doUpload()" style="display:none">Wgraj pliki</button>
    </div>`;

    // Setup drag & drop
    const dropArea = document.getElementById('upload-drop-area');
    ['dragenter', 'dragover'].forEach(ev => {
        dropArea.addEventListener(ev, e => { e.preventDefault(); dropArea.classList.add('dragover'); });
    });
    ['dragleave', 'drop'].forEach(ev => {
        dropArea.addEventListener(ev, e => { e.preventDefault(); dropArea.classList.remove('dragover'); });
    });
    dropArea.addEventListener('drop', e => handleFileSelect(e.dataTransfer.files));

    // Char counter
    const captionEl = document.getElementById('upload-caption');
    if (captionEl) {
        const maxLen = parseInt(captionEl.dataset.max || '2200', 10);
        captionEl.addEventListener('input', () => {
            const count = captionEl.value.length;
            const counter = document.getElementById('upload-char-count');
            counter.textContent = `${count} / ${maxLen}`;
            counter.classList.toggle('over', count > maxLen);
        });
    }
}

let selectedFiles = [];

function handleFileSelect(files) {
    selectedFiles = Array.from(files);
    const list = document.getElementById('upload-file-list');
    list.innerHTML = selectedFiles.map(f =>
        `<div class="upload-file-item"><span class="status-icon">\u25CB</span> ${esc(f.name)} <span style="margin-left:auto">${fmtSize(f.size)}</span></div>`
    ).join('');
    document.getElementById('upload-btn').style.display = selectedFiles.length ? 'inline-flex' : 'none';
}

async function doUpload() {
    if (!selectedFiles.length) return;
    const btn = document.getElementById('upload-btn');
    btn.disabled = true;
    btn.textContent = 'Wgrywanie...';

    const videoType = document.getElementById('upload-type').value;
    const acc = accounts.find(a => a.id === currentAccountId);
    const accType = acc?.type || 'instagram_facebook';

    const formData = new FormData();
    formData.append('video_type', videoType);

    for (const f of selectedFiles) {
        formData.append('files', f);
    }

    try {
        const result = await api('POST', `/accounts/${currentAccountId}/videos/bulk-upload`, formData, true);
        const dupes = (result.results || []).filter(r => !r.ok && r.error && r.error.startsWith('Duplikat'));
        const otherErrs = (result.results || []).filter(r => !r.ok && (!r.error || !r.error.startsWith('Duplikat')));
        if (dupes.length > 0) toast(`Pominięto ${dupes.length} duplikatów: ${dupes.map(d => d.filename).join(', ')}`, 'error');
        if (otherErrs.length > 0) toast(`Błąd dla ${otherErrs.length} plików: ${otherErrs.map(d => `${d.filename} (${d.error || 'błąd'})`).join(', ')}`, 'error');
        if (result.uploaded > 0) toast(`Wgrano ${result.uploaded} plik\u00f3w`, 'success');

        // Update uploaded videos with metadata
        const uploadedIds = result.results.filter(r => r.ok).map(r => r.id);
        for (const videoId of uploadedIds) {
            const updateData = {};

            if (accType === 'youtube') {
                const ytTitle = document.getElementById('upload-yt-title')?.value;
                const ytDesc = document.getElementById('upload-yt-desc')?.value;
                const ytTags = document.getElementById('upload-yt-tags')?.value;
                const ytPrivacy = document.getElementById('upload-yt-privacy')?.value;
                if (ytTitle) updateData.yt_title = ytTitle;
                if (ytDesc) updateData.yt_description = ytDesc;
                if (ytTags) updateData.yt_tags = ytTags.split(',').map(t => t.trim()).filter(Boolean);
                if (ytPrivacy) updateData.yt_privacy = ytPrivacy;
            } else if (accType === 'instagram_facebook') {
                const caption = document.getElementById('upload-caption')?.value;
                if (caption) updateData.caption = caption;
                const fbTitle = document.getElementById('upload-fb-title')?.value;
                if (fbTitle) updateData.fb_title = fbTitle;
                const targetIg = document.getElementById('upload-target-ig');
                const targetFb = document.getElementById('upload-target-fb');
                if (targetIg) updateData.target_ig = targetIg.checked;
                if (targetFb) updateData.target_fb = targetFb.checked;
            } else {
                const caption = document.getElementById('upload-caption')?.value;
                if (caption) updateData.caption = caption;
                if (accType === 'tiktok') {
                    const ttPrivacy = document.getElementById('upload-tt-privacy')?.value;
                    if (ttPrivacy) updateData.tt_privacy_level = ttPrivacy;
                }
            }

            if (Object.keys(updateData).length) {
                await api('PUT', `/videos/${videoId}`, updateData);
            }
        }

        // Show results
        const list = document.getElementById('upload-file-list');
        list.innerHTML = result.results.map(r =>
            `<div class="upload-file-item">
                <span class="status-icon ${r.ok ? 'ok' : 'err'}">${r.ok ? '\u2713' : '\u2717'}</span>
                ${esc(r.filename)} ${r.error ? `<span style="color:var(--red)">${esc(r.error)}</span>` : ''}
            </div>`
        ).join('');

        selectedFiles = [];
        btn.style.display = 'none';
        await loadAccounts();
    } catch (e) {
        toast('B\u0142\u0105d uploadu: ' + e.message, 'error');
    }
    btn.disabled = false;
    btn.textContent = 'Wgraj pliki';
}

// ── Schedule Tab ────────────────────────────────────────────────────

function buildHourOptions(selected) {
    let opts = '';
    for (let h = 0; h < 24; h++) {
        const val = String(h).padStart(2, '0');
        opts += `<option value="${val}" ${val === selected ? 'selected' : ''}>${val}</option>`;
    }
    return opts;
}

function buildMinuteOptions(selected) {
    const mins = [];
    for (let m = 0; m < 60; m += 5) {
        mins.push(String(m).padStart(2, '0'));
    }
    if (selected && /^\d{2}$/.test(selected) && !mins.includes(selected)) {
        mins.push(selected);
        mins.sort();
    }
    return mins.map(val => `<option value="${val}" ${val === selected ? 'selected' : ''}>${val}</option>`).join('');
}

async function renderSchedule(container) {
    try {
        const schedule = await api('GET', `/accounts/${currentAccountId}/schedule`);
        const acc = accounts.find(a => a.id === currentAccountId);
        const isIGFB = acc?.type === 'instagram_facebook';

        const days = ['pon', 'wt', '\u015br', 'czw', 'pt', 'sob', 'nd'];
        const daysEn = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];
        const activeDays = schedule.day_of_week === '*' ? daysEn : schedule.day_of_week.split(',').map(d => d.trim());

        const times = (schedule.publish_times || []).slice().sort();

        let html = `<div class="tab-content active">
            <div class="schedule-panel">
                <h3>Harmonogram publikacji</h3>

                <div class="schedule-row" style="margin-bottom:16px">
                    <div class="schedule-field">
                        <label>Dni tygodnia</label>
                        <div class="days-selector">
                            ${days.map((d, i) => `<button type="button" class="day-btn ${activeDays.includes(daysEn[i]) ? 'active' : ''}"
                                data-day="${daysEn[i]}" onclick="toggleDay(this)">${d}</button>`).join('')}
                        </div>
                    </div>
                    <div class="schedule-field">
                        <label>Aktywny</label>
                        <select id="sched-enabled">
                            <option value="1" ${schedule.enabled ? 'selected' : ''}>Tak</option>
                            <option value="0" ${!schedule.enabled ? 'selected' : ''}>Nie</option>
                        </select>
                    </div>
                </div>

                <div class="schedule-section" style="margin-bottom:16px">
                    <label class="schedule-section-label">Godziny publikacji (ka\u017cda = 1 film)</label>
                    <div id="sched-times-list">
                        ${times.map((t, idx) => {
                            const [h, m] = t.split(':');
                            return `<div class="time-slot" data-idx="${idx}">
                                <select class="time-hour">${buildHourOptions(h)}</select>
                                <span class="time-sep">:</span>
                                <select class="time-minute">${buildMinuteOptions(m)}</select>
                                <button type="button" class="btn-remove-time" onclick="removeTimeSlot(this)" title="Usu\u0144">\u00d7</button>
                            </div>`;
                        }).join('')}
                    </div>
                    <button type="button" class="btn btn-sm" onclick="addTimeSlot()" style="margin-top:8px">+ Dodaj godzin\u0119</button>
                    <div class="schedule-hint" id="sched-summary"></div>
                </div>`;

        if (isIGFB) {
            html += `<div class="schedule-row" style="margin-bottom:16px">
                <div class="schedule-field">
                    <label>Platformy</label>
                    <div class="platform-toggles">
                        <label class="platform-toggle">
                            <input type="checkbox" id="sched-ig" ${acc.publish_to_ig ? 'checked' : ''}>
                            Instagram
                        </label>
                        <label class="platform-toggle">
                            <input type="checkbox" id="sched-fb" ${acc.publish_to_fb ? 'checked' : ''}>
                            Facebook
                        </label>
                    </div>
                </div>
                <div class="schedule-field" style="margin-top:12px">
                    <label>Rolki pr\u00f3bne (Trial Reels)</label>
                    <div class="platform-toggles">
                        <label class="platform-toggle">
                            <input type="checkbox" id="sched-trial" ${acc.ig_trial_reels ? 'checked' : ''}>
                            Wszystkie rolki jako pr\u00f3bne
                        </label>
                    </div>
                    <div class="schedule-hint">Rolki pr\u00f3bne s\u0105 najpierw pokazywane tylko nieobserwuj\u0105cym. Je\u015bli dobrze performuj\u0105, trafiaj\u0105 do obserwuj\u0105cych.</div>
                </div>
            </div>`;

            const storyEnabled = !!schedule.story_enabled;
            const storyTimes = (schedule.story_times || ['09:00']).slice().sort();
            const storySource = schedule.story_source || 'archive';
            const storySkip = schedule.story_queue_skip ?? 5;
            html += `<div class="schedule-section" style="margin-bottom:16px;border-top:1px solid var(--border);padding-top:16px">
                <div style="display:flex;align-items:center;gap:12px;margin-bottom:12px">
                    <span style="font-weight:600;font-size:13px">Auto-relacje (Instagram)</span>
                    <label class="platform-toggle">
                        <input type="checkbox" id="story-enabled" ${storyEnabled ? 'checked' : ''}
                            onchange="toggleStoryConfig(this.checked)">
                        W\u0142\u0105cz
                    </label>
                </div>
                <div id="story-config" style="display:${storyEnabled ? 'block' : 'none'}">
                    <div class="schedule-hint" style="margin-bottom:10px">
                        Ka\u017cda godzina = 1 relacja dziennie na Instagramie z losowego filmu.
                        Na Facebooku mo\u017cesz r\u0119cznie klikn\u0105\u0107 \u201eUdost\u0119pnij w relacji\u201d pod opublikowan\u0105 relacj\u0105 IG.
                    </div>
                    <div class="schedule-section" style="margin-bottom:12px">
                        <label class="schedule-section-label">Godziny relacji</label>
                        <div id="story-times-list">
                            ${storyTimes.map((t) => {
                                const [h, m] = t.split(':');
                                return `<div class="time-slot">
                                    <select class="story-hour">${buildHourOptions(h)}</select>
                                    <span class="time-sep">:</span>
                                    <select class="story-minute">${buildMinuteOptions(m)}</select>
                                    <button type="button" class="btn-remove-time" onclick="removeStorySlot(this)" title="Usu\u0144">\u00d7</button>
                                </div>`;
                            }).join('')}
                        </div>
                        <button type="button" class="btn btn-sm" onclick="addStorySlot()" style="margin-top:8px">+ Dodaj godzin\u0119</button>
                    </div>
                    <div class="schedule-row">
                        <div class="schedule-field">
                            <label>\u0179r\u00f3d\u0142o film\u00f3w</label>
                            <select id="story-source" onchange="toggleStorySkip(this.value)">
                                <option value="archive" ${storySource === 'archive' ? 'selected' : ''}>Archiwum (ju\u017c opublikowane)</option>
                                <option value="queue_skip" ${storySource === 'queue_skip' ? 'selected' : ''}>Kolejka (pomij pierwszych N)</option>
                            </select>
                            <div class="schedule-hint">Archiwum \u2014 bezpieczne, nie spoileruje nadchodz\u0105cych post\u00f3w.</div>
                        </div>
                        <div class="schedule-field" id="story-skip-field" style="display:${storySource === 'queue_skip' ? 'block' : 'none'}">
                            <label>Pomij pierwszych N z kolejki</label>
                            <input type="number" id="story-queue-skip" value="${storySkip}" min="1" max="50" style="width:80px">
                            <div class="schedule-hint">Np. 5 = pierwsze 5 film\u00f3w w kolejce jest chronione.</div>
                        </div>
                    </div>
                </div>
            </div>`;
        }

        html += `<div style="margin-top:16px">
                    <button class="btn btn-primary" onclick="saveSchedule()">Zapisz harmonogram</button>
                </div>
            </div>`;

        // Show active scheduler jobs
        const jobs = await api('GET', '/scheduler/jobs');
        const myJobs = jobs.filter(j => j.account_id === currentAccountId);
        if (myJobs.length > 0) {
            html += `<h3 style="font-size:14px;margin-bottom:12px">Aktywne zadania schedulera</h3>
                <div class="scheduler-grid">`;
            for (const j of myJobs) {
                html += `<div class="scheduler-card">
                    <h4>${j.time}</h4>
                    <div class="detail">Nast\u0119pne: ${j.next_run ? fmtDate(j.next_run) : 'N/A'}</div>
                </div>`;
            }
            html += '</div>';
        }

        html += '</div>';
        container.innerHTML = html;
        updateSchedSummary();
    } catch (e) {
        container.innerHTML = `<div class="tab-content active"><p style="color:var(--red)">B\u0142\u0105d: ${esc(e.message)}</p></div>`;
    }
}

function toggleDay(btn) {
    btn.classList.toggle('active');
    updateSchedSummary();
}

function addTimeSlot() {
    const list = document.getElementById('sched-times-list');
    const div = document.createElement('div');
    div.className = 'time-slot';
    div.innerHTML = `
        <select class="time-hour">${buildHourOptions('12')}</select>
        <span class="time-sep">:</span>
        <select class="time-minute">${buildMinuteOptions('00')}</select>
        <button type="button" class="btn-remove-time" onclick="removeTimeSlot(this)" title="Usu\u0144">\u00d7</button>
    `;
    list.appendChild(div);
    updateSchedSummary();
}

function removeTimeSlot(btn) {
    btn.closest('.time-slot').remove();
    updateSchedSummary();
}

function toggleStoryConfig(enabled) {
    const el = document.getElementById('story-config');
    if (el) el.style.display = enabled ? 'block' : 'none';
}

function toggleStorySkip(val) {
    const el = document.getElementById('story-skip-field');
    if (el) el.style.display = val === 'queue_skip' ? 'block' : 'none';
}

function addStorySlot() {
    const list = document.getElementById('story-times-list');
    const div = document.createElement('div');
    div.className = 'time-slot';
    div.innerHTML = `
        <select class="story-hour">${buildHourOptions('09')}</select>
        <span class="time-sep">:</span>
        <select class="story-minute">${buildMinuteOptions('00')}</select>
        <button type="button" class="btn-remove-time" onclick="removeStorySlot(this)" title="Usu\u0144">\u00d7</button>
    `;
    list.appendChild(div);
}

function removeStorySlot(btn) {
    btn.closest('.time-slot').remove();
}

function getStoryTimes() {
    return Array.from(document.querySelectorAll('#story-times-list .time-slot')).map(slot => {
        const h = slot.querySelector('.story-hour').value;
        const m = slot.querySelector('.story-minute').value;
        return `${h}:${m}`;
    }).sort();
}

function getScheduleTimes() {
    return Array.from(document.querySelectorAll('#sched-times-list .time-slot')).map(slot => {
        const h = slot.querySelector('.time-hour').value;
        const m = slot.querySelector('.time-minute').value;
        return `${h}:${m}`;
    }).sort();
}

function updateSchedSummary() {
    const el = document.getElementById('sched-summary');
    if (!el) return;
    const times = getScheduleTimes();
    const dayCount = document.querySelectorAll('.day-btn.active').length;
    if (times.length === 0) {
        el.textContent = 'Brak godzin \u2014 automatyczne publikowanie wy\u0142\u0105czone';
    } else {
        el.textContent = `${times.length} film${times.length === 1 ? '' : times.length < 5 ? 'y' : '\u00f3w'} dziennie \u00d7 ${dayCount} dni = ${times.length * dayCount} tygodniowo`;
    }
}

async function saveSchedule() {
    const activeDays = Array.from(document.querySelectorAll('.day-btn.active')).map(b => b.dataset.day);
    const times = getScheduleTimes();
    const enabled = document.getElementById('sched-enabled').value === '1';

    if (times.length === 0 && enabled) {
        toast('Dodaj przynajmniej jedn\u0105 godzin\u0119 publikacji', 'error');
        return;
    }

    // Check for duplicate times
    const unique = [...new Set(times)];
    if (unique.length !== times.length) {
        toast('Usu\u0144 zduplikowane godziny', 'error');
        return;
    }

    try {
        const acc = accounts.find(a => a.id === currentAccountId);
        const schedPayload = {
            day_of_week: activeDays.length === 7 ? '*' : activeDays.join(','),
            publish_times: times,
            max_per_day: times.length,
            enabled: enabled,
        };

        if (acc?.type === 'instagram_facebook') {
            schedPayload.story_enabled = document.getElementById('story-enabled')?.checked ?? false;
            schedPayload.story_times = getStoryTimes();
            schedPayload.story_source = document.getElementById('story-source')?.value ?? 'archive';
            schedPayload.story_queue_skip = parseInt(document.getElementById('story-queue-skip')?.value ?? '5', 10);
        }

        await api('PUT', `/accounts/${currentAccountId}/schedule`, schedPayload);

        // Save platform toggles
        if (acc?.type === 'instagram_facebook') {
            await api('PUT', `/accounts/${currentAccountId}`, {
                publish_to_ig: document.getElementById('sched-ig')?.checked ?? true,
                publish_to_fb: document.getElementById('sched-fb')?.checked ?? true,
                ig_trial_reels: document.getElementById('sched-trial')?.checked ?? false,
            });
        }

        toast('Harmonogram zapisany', 'success');
        await loadAccounts();
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

// ── Logs Tab ────────────────────────────────────────────────────────

async function renderLogs(container) {
    try {
        const logs = await api('GET', `/logs?account_id=${currentAccountId}&limit=100`);
        if (logs.length === 0) {
            container.innerHTML = `<div class="tab-content active"><div class="empty-state">
                <div class="empty-state-text">Brak log\u00f3w</div>
            </div></div>`;
            return;
        }

        let html = `<div class="tab-content active">
            <table class="logs-table">
                <thead><tr>
                    <th>Data</th><th>Platforma</th><th>Status</th><th>Szczeg\u00f3\u0142y</th>
                </tr></thead><tbody>`;
        for (const log of logs) {
            const pCls = log.platform === 'instagram' ? 'ig'
                : log.platform === 'facebook' || log.platform === 'facebook_comment' ? 'fb'
                : log.platform === 'ig_story' || log.platform === 'fb_story' ? 'story'
                : log.platform === 'tiktok' ? 'tt'
                : log.platform === 'linkedin' ? 'li'
                : log.platform === 'x' ? 'x'
                : 'yt';
            html += `<tr>
                <td>${fmtDate(log.created_at)}</td>
                <td><span class="platform-badge ${pCls}">${esc(log.platform)}</span></td>
                <td><span class="status-badge ${esc(log.status)}">${esc(log.status)}</span></td>
                <td>${esc(log.error_message || '-')}</td>
            </tr>`;
        }
        html += '</tbody></table></div>';
        container.innerHTML = html;
    } catch (e) {
        container.innerHTML = `<div class="tab-content active"><p style="color:var(--red)">B\u0142\u0105d: ${esc(e.message)}</p></div>`;
    }
}

// ── Settings Tab ────────────────────────────────────────────────────

async function renderSettings(container) {
    const acc = accounts.find(a => a.id === currentAccountId);
    if (!acc) return;
    const accType = acc.type;
    const typeMeta = ACCOUNT_TYPE_META[accType] || ACCOUNT_TYPE_META.instagram_facebook;

    // Fetch actual tokens
    let tokens = {};
    try {
        tokens = await api('GET', `/accounts/${currentAccountId}/tokens`);
    } catch (e) {}

    let html = `<div class="tab-content active">
        <div class="settings-section">
            <h3>Informacje o koncie</h3>
            <div class="form-group">
                <label>Nazwa konta</label>
                <input type="text" id="settings-name" value="${esc(acc.name)}" placeholder="Nazwa konta">
            </div>
            <div class="setting-row"><span class="setting-label">Typ</span><span class="setting-value">${esc(typeMeta.label)}</span></div>
            <div class="setting-row"><span class="setting-label">ID</span><span class="setting-value">${acc.id}</span></div>
            <div class="setting-row"><span class="setting-label">Utworzono</span><span class="setting-value">${fmtDate(acc.created_at)}</span></div>`;

    if (accType === 'youtube') {
        html += `<div class="setting-row"><span class="setting-label">Kana\u0142</span><span class="setting-value">${esc(acc.yt_channel_name || '-')}</span></div>
            <div class="setting-row"><span class="setting-label">Channel ID</span><span class="setting-value">${esc(acc.yt_channel_id || '-')}</span></div>
            <div class="setting-row"><span class="setting-label">Subskrybenci</span><span class="setting-value">${fmtNum(acc.yt_subscribers)}</span></div>`;
    } else if (accType === 'tiktok') {
        html += `<div class="setting-row"><span class="setting-label">TikTok Username</span><span class="setting-value">${acc.tt_username ? '@' + esc(acc.tt_username) : '-'}</span></div>
            <div class="setting-row"><span class="setting-label">Display Name</span><span class="setting-value">${esc(acc.tt_display_name || '-')}</span></div>
            <div class="setting-row"><span class="setting-label">Open ID</span><span class="setting-value">${esc(acc.tt_open_id || '-')}</span></div>
            <div class="setting-row"><span class="setting-label">Obserwuj\u0105cy</span><span class="setting-value">${fmtNum(acc.tt_followers)}</span></div>
            <div class="setting-row"><span class="setting-label">Film\u00f3w</span><span class="setting-value">${fmtNum(acc.tt_video_count)}</span></div>`;
    } else if (accType === 'linkedin') {
        html += `<div class="setting-row"><span class="setting-label">Profil</span><span class="setting-value">${esc(acc.li_display_name || '-')}</span></div>
            <div class="setting-row"><span class="setting-label">Person URN</span><span class="setting-value">${esc(acc.li_person_urn || '-')}</span></div>
            <div class="setting-row"><span class="setting-label">Organization URN</span><span class="setting-value">${esc(acc.li_organization_urn || 'Brak (publikacja jako profil osobisty)')}</span></div>
            <div class="setting-row"><span class="setting-label">Obserwuj\u0105cy</span><span class="setting-value">${fmtNum(acc.li_followers)}</span></div>`;
    } else if (accType === 'x') {
        html += `<div class="setting-row"><span class="setting-label">X Username</span><span class="setting-value">${acc.x_username ? '@' + esc(acc.x_username) : '-'}</span></div>
            <div class="setting-row"><span class="setting-label">Display Name</span><span class="setting-value">${esc(acc.x_display_name || '-')}</span></div>
            <div class="setting-row"><span class="setting-label">User ID</span><span class="setting-value">${esc(acc.x_user_id || '-')}</span></div>
            <div class="setting-row"><span class="setting-label">Obserwuj\u0105cy</span><span class="setting-value">${fmtNum(acc.x_followers)}</span></div>
            <div class="setting-row"><span class="setting-label">Post\u00f3w</span><span class="setting-value">${fmtNum(acc.x_tweet_count)}</span></div>`;
    } else {
        html += `<div class="setting-row"><span class="setting-label">IG Username</span><span class="setting-value">@${esc(acc.ig_username || '-')}</span></div>
            <div class="setting-row"><span class="setting-label">IG User ID</span><span class="setting-value">${esc(acc.ig_user_id || '-')}</span></div>
            <div class="setting-row"><span class="setting-label">FB Page ID</span><span class="setting-value">${esc(acc.fb_page_id || '-')}</span></div>
            <div class="setting-row"><span class="setting-label">FB Page</span><span class="setting-value">${esc(acc.fb_page_name || '-')}</span></div>
            <div class="setting-row"><span class="setting-label">IG Obserwuj\u0105cy</span><span class="setting-value">${fmtNum(acc.ig_followers)}</span></div>
            <div class="setting-row"><span class="setting-label">FB Obserwuj\u0105cy</span><span class="setting-value">${fmtNum(acc.fb_followers)}</span></div>`;
    }

    html += `</div>
        <div class="settings-section">
            <h3>Klucze API i opcje publikacji <button class="btn btn-sm" style="margin-left:8px" onclick="toggleTokenVisibility()">Poka\u017c / Ukryj</button></h3>`;

    if (accType === 'youtube') {
        html += tokenField('Client ID', 'settings-token', tokens.yt_client_id, 'OAuth Client ID', 'Google OAuth2 Client ID')
            + tokenField('Client Secret', 'settings-yt-secret', tokens.yt_client_secret, 'Client Secret')
            + tokenField('Refresh Token', 'settings-yt-refresh', tokens.yt_refresh_token, 'Refresh Token');
    } else if (accType === 'tiktok') {
        const priv = tokens.tt_privacy_level || acc.tt_privacy_level || 'PUBLIC_TO_EVERYONE';
        html += tokenField('TikTok Client Key', 'settings-tt-key', tokens.tt_client_key, 'aw...', 'Client Key z TikTok for Developers')
            + tokenField('TikTok Client Secret', 'settings-tt-secret', tokens.tt_client_secret, 'Client Secret')
            + tokenField('Access Token', 'settings-tt-access', tokens.tt_access_token, 'act....', 'Uzupe\u0142niany automatycznie po OAuth')
            + tokenField('Refresh Token', 'settings-tt-refresh', tokens.tt_refresh_token, 'rft....', 'Rotowany automatycznie przy od\u015bwie\u017caniu')
            + `<div class="form-group">
                <label>Domy\u015blna prywatno\u015b\u0107 film\u00f3w</label>
                <select id="settings-tt-privacy">
                    <option value="PUBLIC_TO_EVERYONE" ${priv === 'PUBLIC_TO_EVERYONE' ? 'selected' : ''}>Publiczny (PUBLIC_TO_EVERYONE)</option>
                    <option value="MUTUAL_FOLLOW_FRIENDS" ${priv === 'MUTUAL_FOLLOW_FRIENDS' ? 'selected' : ''}>Znajomi (MUTUAL_FOLLOW_FRIENDS)</option>
                    <option value="FOLLOWER_OF_CREATOR" ${priv === 'FOLLOWER_OF_CREATOR' ? 'selected' : ''}>Obserwuj\u0105cy (FOLLOWER_OF_CREATOR)</option>
                    <option value="SELF_ONLY" ${priv === 'SELF_ONLY' ? 'selected' : ''}>Tylko ja (SELF_ONLY \u2014 wymagane dla niezweryfikowanych aplikacji)</option>
                </select>
            </div>
            <div class="form-group">
                <label>Ograniczenia interakcji TikTok</label>
                <div class="platform-toggles">
                    <label class="platform-toggle"><input type="checkbox" id="settings-tt-no-duet" ${acc.tt_disable_duet ? 'checked' : ''}> Wy\u0142\u0105cz Duet</label>
                    <label class="platform-toggle"><input type="checkbox" id="settings-tt-no-stitch" ${acc.tt_disable_stitch ? 'checked' : ''}> Wy\u0142\u0105cz Stitch</label>
                    <label class="platform-toggle"><input type="checkbox" id="settings-tt-no-comment" ${acc.tt_disable_comment ? 'checked' : ''}> Wy\u0142\u0105cz komentarze</label>
                </div>
            </div>`;
    } else if (accType === 'linkedin') {
        const vis = tokens.li_visibility || acc.li_visibility || 'PUBLIC';
        html += tokenField('LinkedIn Client ID', 'settings-li-client-id', tokens.li_client_id, 'Client ID', 'Z LinkedIn Developers Portal')
            + tokenField('LinkedIn Client Secret', 'settings-li-client-secret', tokens.li_client_secret, 'Client Secret')
            + tokenField('Access Token', 'settings-li-access', tokens.li_access_token, 'AQV...', 'Uzupe\u0142niany automatycznie po OAuth')
            + tokenField('Refresh Token', 'settings-li-refresh', tokens.li_refresh_token, 'Refresh Token (je\u015bli dost\u0119pny)')
            + `<div class="form-group">
                <label>Person URN <span style="color:var(--text-muted)">(pobierany przez OAuth)</span></label>
                <div class="token-input-row">
                    <input type="text" id="settings-li-person-urn" value="${esc(tokens.li_person_urn || '')}"
                           placeholder="urn:li:person:xxxxxxxx" style="font-family:var(--font-mono);flex:1">
                    <button class="btn btn-sm btn-copy" onclick="copyField('settings-li-person-urn')" title="Kopiuj">Kopiuj</button>
                </div>
            </div>
            <div class="form-group">
                <label>Organization URN <span style="color:var(--text-muted)">(opcjonalnie \u2014 dla strony firmowej)</span></label>
                <div class="token-input-row">
                    <input type="text" id="settings-li-org-urn" value="${esc(tokens.li_organization_urn || '')}"
                           placeholder="urn:li:organization:12345678" style="font-family:var(--font-mono);flex:1">
                    <button class="btn btn-sm btn-copy" onclick="copyField('settings-li-org-urn')" title="Kopiuj">Kopiuj</button>
                </div>
                <div class="form-hint">Je\u015bli ustawione, posty publikowane s\u0105 jako strona firmowa (wymaga uprawnie\u0144 w_organization_social). Zostaw puste dla profilu osobistego.</div>
            </div>
            <div class="form-group">
                <label>Widoczno\u015b\u0107 post\u00f3w</label>
                <select id="settings-li-visibility">
                    <option value="PUBLIC" ${vis === 'PUBLIC' ? 'selected' : ''}>Publiczny (PUBLIC)</option>
                    <option value="CONNECTIONS" ${vis === 'CONNECTIONS' ? 'selected' : ''}>Tylko kontakty (CONNECTIONS)</option>
                </select>
            </div>`;
    } else if (accType === 'x') {
        html += tokenField('X OAuth 2.0 Client ID', 'settings-x-client-id', tokens.x_client_id, 'Client ID', 'OAuth 2.0 Client ID z X Developer Portal')
            + tokenField('X Client Secret', 'settings-x-client-secret', tokens.x_client_secret, 'Client Secret (opcjonalny dla aplikacji publicznych PKCE)')
            + tokenField('Access Token', 'settings-x-access', tokens.x_access_token, 'Access Token', 'Uzupe\u0142niany automatycznie po OAuth')
            + tokenField('Refresh Token', 'settings-x-refresh', tokens.x_refresh_token, 'Refresh Token', 'Wymaga scope offline.access; rotowany automatycznie')
            + `<div class="form-group">
                <label>Limit d\u0142ugo\u015bci posta</label>
                <div class="platform-toggles">
                    <label class="platform-toggle">
                        <input type="checkbox" id="settings-x-long-posts" ${acc.x_long_posts ? 'checked' : ''}>
                        X Premium (d\u0142ugie posty do 25 000 znak\u00f3w)
                    </label>
                </div>
            </div>`;
    } else {
        html += tokenField('Facebook Access Token', 'settings-token', tokens.fb_access_token, 'EAAx...', 'Page Access Token z Graph API')
            + `<div class="form-group">
                <label>Facebook Page ID</label>
                <div class="token-input-row">
                    <input type="text" id="settings-fb-page-id" value="${esc(tokens.fb_page_id || '')}"
                           placeholder="np. 1026165970576023" style="font-family:var(--font-mono);flex:1">
                    <button class="btn btn-sm btn-copy" onclick="copyField('settings-fb-page-id')" title="Kopiuj">Kopiuj</button>
                </div>
            </div>
            <div class="form-group">
                <label>Instagram User ID</label>
                <div class="token-input-row">
                    <input type="text" id="settings-ig-user-id" value="${esc(tokens.ig_user_id || '')}"
                           placeholder="np. 17841477144493942" style="font-family:var(--font-mono);flex:1">
                    <button class="btn btn-sm btn-copy" onclick="copyField('settings-ig-user-id')" title="Kopiuj">Kopiuj</button>
                </div>
            </div>`;
    }

    html += `<button class="btn btn-primary" onclick="saveAccountSettings()">Zapisz</button>
        </div>`;

    // OAuth 2.0 sections
    if (accType === 'youtube') {
        html += `<div class="settings-section">
            <h3>Autoryzacja YouTube</h3>
            <p style="font-size:12px;color:var(--text-dim);margin-bottom:12px">
                Aby po\u0142\u0105czy\u0107 konto YouTube, zapisz Client ID i Secret powy\u017cej, a nast\u0119pnie kliknij przycisk.
            </p>
            <button class="btn btn-primary" onclick="startPlatformOAuth('youtube', ${acc.id})">Autoryzuj przez Google</button>
        </div>`;
    } else if (accType === 'tiktok') {
        html += `<div class="settings-section">
            <h3>Autoryzacja TikTok (OAuth 2.0 PKCE)</h3>
            <p style="font-size:12px;color:var(--text-dim);margin-bottom:12px">
                Zapisz Client Key i Client Secret powy\u017cej (oraz ustaw Redirect URI w TikTok Developers Portal), a nast\u0119pnie przejd\u017a przez autoryzacj\u0119.
            </p>
            <button class="btn btn-primary" onclick="startPlatformOAuth('tiktok', ${acc.id})">Autoryzuj przez TikTok</button>
        </div>`;
    } else if (accType === 'linkedin') {
        html += `<div class="settings-section">
            <h3>Autoryzacja LinkedIn (OAuth 2.0)</h3>
            <p style="font-size:12px;color:var(--text-dim);margin-bottom:12px">
                Zapisz Client ID i Client Secret powy\u017cej, a nast\u0119pnie po\u0142\u0105cz konto przez LinkedIn OAuth.
            </p>
            <div class="form-group">
                <label class="platform-toggle">
                    <input type="checkbox" id="li-oauth-include-org" ${acc.li_organization_urn ? 'checked' : ''}>
                    Uwzgl\u0119dnij uprawnienia strony firmowej (r_organization_social, w_organization_social)
                </label>
            </div>
            <button class="btn btn-primary" onclick="startLinkedInOAuth(${acc.id})">Autoryzuj przez LinkedIn</button>
        </div>`;
    } else if (accType === 'x') {
        html += `<div class="settings-section">
            <h3>Autoryzacja X (OAuth 2.0 PKCE)</h3>
            <p style="font-size:12px;color:var(--text-dim);margin-bottom:12px">
                Zapisz Client ID (i opcjonalnie Client Secret dla aplikacji poufnej) powy\u017cej, a nast\u0119pnie po\u0142\u0105cz konto X.
            </p>
            <button class="btn btn-primary" onclick="startPlatformOAuth('x', ${acc.id})">Autoryzuj przez X</button>
        </div>`;
    }

    // Sync published videos
    html += `<div class="settings-section">
        <h3>Synchronizacja</h3>
        <p style="font-size:12px;color:var(--text-dim);margin-bottom:12px">
            Pobierz list\u0119 opublikowanych film\u00f3w z ${esc(typeMeta.syncLabel)} i zapisz w bazie danych.
        </p>
        <button class="btn" onclick="syncPublished(${acc.id})">Pobierz opublikowane filmy</button>
    </div>`;

    html += `<div class="settings-section">
            <h3 style="color:var(--red)">Strefa niebezpieczna</h3>
            <p style="font-size:12px;color:var(--text-dim);margin-bottom:12px">Usuni\u0119cie konta jest nieodwracalne.</p>
            <button class="btn btn-danger" onclick="confirmDeleteAccount(${acc.id})">Usu\u0144 konto</button>
        </div>
    </div>`;

    container.innerHTML = html;
}

function tokenField(label, id, value, placeholder, hint) {
    return `<div class="form-group">
        <label>${label}</label>
        <div class="token-input-row">
            <input type="password" class="token-field" id="${id}" value="${esc(value || '')}"
                   placeholder="${placeholder}" style="flex:1;font-family:var(--font-mono);font-size:12px">
            <button class="btn btn-sm btn-copy" onclick="copyField('${id}')" title="Kopiuj">Kopiuj</button>
        </div>
        ${hint ? `<div class="form-hint">${hint}</div>` : ''}
    </div>`;
}

function copyField(id) {
    const el = document.getElementById(id);
    if (!el || !el.value) { toast('Brak warto\u015bci', 'info'); return; }
    navigator.clipboard.writeText(el.value).then(() => {
        toast('Skopiowano do schowka', 'success');
    }).catch(() => {
        // Fallback
        const origType = el.type;
        el.type = 'text';
        el.select();
        document.execCommand('copy');
        el.type = origType;
        toast('Skopiowano do schowka', 'success');
    });
}

function toggleTokenVisibility() {
    document.querySelectorAll('.token-field').forEach(el => {
        el.type = el.type === 'password' ? 'text' : 'password';
    });
}

async function saveAccountSettings() {
    const acc = accounts.find(a => a.id === currentAccountId);
    const accType = acc?.type || 'instagram_facebook';
    const data = {};

    const name = document.getElementById('settings-name')?.value?.trim();
    if (name && name !== acc.name) data.name = name;

    if (accType === 'youtube') {
        const clientId = document.getElementById('settings-token')?.value;
        const clientSecret = document.getElementById('settings-yt-secret')?.value;
        const refreshToken = document.getElementById('settings-yt-refresh')?.value;
        if (clientId) data.yt_client_id = clientId;
        if (clientSecret) data.yt_client_secret = clientSecret;
        if (refreshToken) data.yt_refresh_token = refreshToken;
    } else if (accType === 'tiktok') {
        const key = document.getElementById('settings-tt-key')?.value?.trim();
        const secret = document.getElementById('settings-tt-secret')?.value?.trim();
        const access = document.getElementById('settings-tt-access')?.value?.trim();
        const refresh = document.getElementById('settings-tt-refresh')?.value?.trim();
        const privacy = document.getElementById('settings-tt-privacy')?.value;
        if (key) data.tt_client_key = key;
        if (secret) data.tt_client_secret = secret;
        if (access) data.tt_access_token = access;
        if (refresh) data.tt_refresh_token = refresh;
        if (privacy) data.tt_privacy_level = privacy;
        data.tt_disable_duet = document.getElementById('settings-tt-no-duet')?.checked ?? false;
        data.tt_disable_stitch = document.getElementById('settings-tt-no-stitch')?.checked ?? false;
        data.tt_disable_comment = document.getElementById('settings-tt-no-comment')?.checked ?? false;
    } else if (accType === 'linkedin') {
        const clientId = document.getElementById('settings-li-client-id')?.value?.trim();
        const clientSecret = document.getElementById('settings-li-client-secret')?.value?.trim();
        const access = document.getElementById('settings-li-access')?.value?.trim();
        const refresh = document.getElementById('settings-li-refresh')?.value?.trim();
        const personUrn = document.getElementById('settings-li-person-urn')?.value?.trim();
        const orgUrn = document.getElementById('settings-li-org-urn')?.value?.trim();
        const visibility = document.getElementById('settings-li-visibility')?.value;
        if (clientId) data.li_client_id = clientId;
        if (clientSecret) data.li_client_secret = clientSecret;
        if (access) data.li_access_token = access;
        if (refresh) data.li_refresh_token = refresh;
        if (personUrn !== undefined && personUrn !== (acc.li_person_urn || '')) data.li_person_urn = personUrn;
        if (orgUrn !== undefined && orgUrn !== (acc.li_organization_urn || '')) data.li_organization_urn = orgUrn;
        if (visibility) data.li_visibility = visibility;
    } else if (accType === 'x') {
        const clientId = document.getElementById('settings-x-client-id')?.value?.trim();
        const clientSecret = document.getElementById('settings-x-client-secret')?.value?.trim();
        const access = document.getElementById('settings-x-access')?.value?.trim();
        const refresh = document.getElementById('settings-x-refresh')?.value?.trim();
        if (clientId) data.x_client_id = clientId;
        if (clientSecret) data.x_client_secret = clientSecret;
        if (access) data.x_access_token = access;
        if (refresh) data.x_refresh_token = refresh;
        data.x_long_posts = document.getElementById('settings-x-long-posts')?.checked ?? false;
    } else {
        const token = document.getElementById('settings-token')?.value;
        const fbPageId = document.getElementById('settings-fb-page-id')?.value;
        const igUserId = document.getElementById('settings-ig-user-id')?.value;
        if (token) data.fb_access_token = token;
        if (fbPageId) data.fb_page_id = fbPageId;
        if (igUserId) data.ig_user_id = igUserId;
    }

    if (Object.keys(data).length === 0) {
        toast('Brak zmian', 'info');
        return;
    }

    try {
        await api('PUT', `/accounts/${currentAccountId}`, data);
        toast('Zapisano ustawienia', 'success');
        await loadAccounts();
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

// ── Video Actions ───────────────────────────────────────────────────

async function publishNow(videoId) {
    if (!confirm('Opublikowa\u0107 teraz?')) return;
    try {
        const result = await api('POST', `/videos/${videoId}/publish`);
        toast('Publikowanie rozpocz\u0119te...', 'info');
        pollPublishStatus(result.job_id);
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

function pollPublishStatus(jobId) {
    const bar = document.getElementById('publish-bar');
    const barText = document.getElementById('publish-bar-text');
    bar.classList.add('active');
    barText.textContent = 'Publikowanie...';

    if (publishPollTimer) clearInterval(publishPollTimer);
    publishPollTimer = setInterval(async () => {
        try {
            const status = await api('GET', `/publish/status/${jobId}`);
            barText.textContent = status.messages?.slice(-1)[0] || status.status;
            if (status.status === 'done' || status.status === 'failed') {
                clearInterval(publishPollTimer);
                publishPollTimer = null;
                setTimeout(() => bar.classList.remove('active'), 3000);
                toast(
                    status.status === 'done' ? 'Opublikowano!' : 'Publikacja nie powiod\u0142a si\u0119',
                    status.status === 'done' ? 'success' : 'error'
                );
                await loadAccounts();
            }
        } catch (e) {
            clearInterval(publishPollTimer);
            bar.classList.remove('active');
        }
    }, 3000);
}

async function retryVideo(videoId) {
    try {
        await api('POST', `/videos/${videoId}/retry`);
        toast('Film wr\u00f3ci\u0142 do kolejki', 'success');
        await loadAccounts();
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

function confirmDeleteVideo(videoId) {
    showConfirmModal('Usun\u0105\u0107 ten film?', async () => {
        try {
            await api('DELETE', `/videos/${videoId}`);
            toast('Film usuni\u0119ty', 'success');
            await loadAccounts();
        } catch (e) {
            toast('B\u0142\u0105d: ' + e.message, 'error');
        }
    });
}

async function moveVideo(videoId, direction, accountId) {
    try {
        const videos = await api('GET', `/accounts/${accountId}/videos?status=queued`);
        const ids = videos.map(v => v.id);
        const idx = ids.indexOf(videoId);
        if (idx === -1) return;
        if (direction === 'up' && idx > 0) {
            [ids[idx], ids[idx - 1]] = [ids[idx - 1], ids[idx]];
        } else if (direction === 'down' && idx < ids.length - 1) {
            [ids[idx], ids[idx + 1]] = [ids[idx + 1], ids[idx]];
        }
        await api('POST', `/accounts/${accountId}/videos/reorder`, { video_ids: ids });
        switchTab('queue');
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

async function moveVideoToPos(videoId, newPosStr, total) {
    const newPos = parseInt(newPosStr);
    if (isNaN(newPos) || newPos < 1 || newPos > total) return;
    try {
        const videos = await api('GET', `/accounts/${currentAccountId}/videos?status=queued`);
        const ids = videos.map(v => v.id);
        const fromIdx = ids.indexOf(videoId);
        if (fromIdx === -1 || fromIdx === newPos - 1) return;
        ids.splice(fromIdx, 1);
        ids.splice(newPos - 1, 0, videoId);
        await api('POST', `/accounts/${currentAccountId}/videos/reorder`, { video_ids: ids });
        switchTab('queue');
    } catch (e) {
        toast('Błąd: ' + e.message, 'error');
    }
}

// ── Copy to Another Account ─────────────────────────────────────────

function showCopyDropdown(event, videoId) {
    event.stopPropagation();
    // Remove existing dropdown
    const old = document.getElementById('copy-dropdown');
    if (old) old.remove();

    const btn = event.currentTarget;
    const rect = btn.getBoundingClientRect();

    const dd = document.createElement('div');
    dd.id = 'copy-dropdown';
    dd.className = 'copy-dropdown';

    const otherAccounts = accounts.filter(a => a.id !== currentAccountId);
    if (!otherAccounts.length) {
        dd.innerHTML = '<div class="copy-dropdown-item" style="color:var(--text-muted)">Brak innych kont</div>';
    } else {
        otherAccounts.forEach(a => {
            const meta = ACCOUNT_TYPE_META[a.type] || ACCOUNT_TYPE_META.instagram_facebook;
            const item = document.createElement('div');
            item.className = 'copy-dropdown-item';
            item.innerHTML = `<span>${esc(a.name)}</span> <span class="copy-type-tag ${meta.cls}">${meta.shortTag}</span>`;
            item.onclick = (e) => { e.stopPropagation(); copyVideoToAccount(videoId, a.id); dd.remove(); };
            dd.appendChild(item);
        });
    }

    document.body.appendChild(dd);

    // Position: prefer below the button, flip up if no space
    const ddH = dd.offsetHeight;
    const spaceBelow = window.innerHeight - rect.bottom;
    dd.style.left = Math.min(rect.left, window.innerWidth - dd.offsetWidth - 8) + 'px';
    if (spaceBelow >= ddH + 4) {
        dd.style.top = (rect.bottom + 4) + 'px';
    } else {
        dd.style.top = (rect.top - ddH - 4) + 'px';
    }

    // Close on outside click
    setTimeout(() => document.addEventListener('click', function handler() {
        dd.remove();
        document.removeEventListener('click', handler);
    }, { once: true }), 0);
}

async function copyVideoToAccount(videoId, targetAccountId) {
    try {
        await api('POST', `/videos/${videoId}/copy`, { target_account_id: targetAccountId });
        toast('Film skopiowany', 'success');
        await loadAccounts();
        switchTab('queue');
    } catch (e) {
        toast('Błąd: ' + e.message, 'error');
    }
}

// ── Comments Tab ────────────────────────────────────────────────────

let commentsFilter = 'unsent';

async function renderComments(container) {
    try {
        const [comments, stats, tone, aiSettings] = await Promise.all([
            api('GET', `/accounts/${currentAccountId}/comments?filter=${commentsFilter}`),
            api('GET', `/accounts/${currentAccountId}/comments/stats`),
            api('GET', `/accounts/${currentAccountId}/comment-tone`),
            api('GET', '/ai-settings').catch(() => null),
        ]);

        const hasAI = Boolean(aiSettings && aiSettings.provider);
        const unsent = (stats.no_reply || 0) + (stats.drafts || 0) + (stats.failed || 0);
        const filters = [
            { key: 'unsent', label: 'Do wysłania', count: unsent },
            { key: 'all', label: 'Wszystkie', count: stats.total },
            { key: 'no_reply', label: 'Bez draftu', count: stats.no_reply },
            { key: 'draft', label: 'Wersje robocze', count: stats.drafts },
            { key: 'sent', label: 'Wysłane', count: stats.sent },
            { key: 'failed', label: 'Błędy', count: stats.failed },
        ];

        let html = `<div class="tab-content active">`;

        // Toolbar
        html += `<div class="comments-toolbar">
            <div class="comments-toolbar-row">
                <button class="btn btn-success" onclick="fetchComments()">Pobierz komentarze</button>
                <button class="btn" onclick="generateAllReplies()" ${!hasAI ? 'disabled title="Skonfiguruj AI w ustawieniach"' : ''}>Generuj odpowiedzi AI</button>
                <button class="btn" onclick="sendAllReplies()" ${stats.drafts === 0 ? 'disabled' : ''}>Wyślij wszystkie (${stats.drafts})</button>
                <button class="btn btn-sm" onclick="exportComments()">Eksport JSON</button>
                <label class="btn btn-sm"><input type="file" accept=".json" onchange="importComments(event)" hidden>Import JSON</label>
                <button class="btn btn-sm" onclick="showAISettingsModal()">Ustawienia AI</button>
            </div>
            <div class="comments-filters">
                ${filters.map(f => `<button class="filter-btn ${commentsFilter === f.key ? 'active' : ''}"
                    onclick="commentsFilter='${f.key}';renderComments(document.getElementById('tab-content-area'))">
                    ${f.label}${f.count !== null ? ` (${f.count})` : ''}
                </button>`).join('')}
            </div>
        </div>`;

        if (comments.length === 0) {
            html += `<p style="color:var(--text-muted);padding:20px">Brak komentarzy${commentsFilter !== 'all' ? ' dla tego filtra' : '. Kliknij "Pobierz komentarze"'}.</p>`;
        } else {
            // Group by video
            const byVideo = {};
            comments.forEach(c => {
                const key = c.platform_video_id || 'unknown';
                if (!byVideo[key]) byVideo[key] = { title: c.video_title, url: c.video_url, desc: c.video_description, platform: c.platform, comments: [] };
                byVideo[key].comments.push(c);
            });

            const fixGroupUrl = (url, platform) => {
                if (!url) return '';
                if (/^https?:\/\//i.test(url)) return url;
                if (url.startsWith('/')) {
                    if (platform === 'facebook') return 'https://www.facebook.com' + url;
                    if (platform === 'instagram') return 'https://www.instagram.com' + url;
                }
                return '';
            };

            const platformBadgeMap = {
                youtube: ['yt', 'YT'],
                instagram: ['ig', 'IG'],
                facebook: ['fb', 'FB'],
                tiktok: ['tt', 'TT'],
                linkedin: ['li', 'LI'],
                x: ['x', 'X'],
            };

            for (const [vid, group] of Object.entries(byVideo)) {
                const [platBadge, platLabel] = platformBadgeMap[group.platform] || ['fb', 'FB'];
                const groupUrl = safeUrl(fixGroupUrl(group.url, group.platform));
                html += `<div class="comment-group">
                    <div class="comment-video-header">
                        <span class="platform-badge ${platBadge}">${platLabel}</span>
                        ${groupUrl
                            ? `<a href="${esc(groupUrl)}" target="_blank" rel="noopener noreferrer" class="comment-video-title">${esc(group.title || 'Bez tytułu')}</a>`
                            : `<span class="comment-video-title">${esc(group.title || 'Bez tytułu')}</span>`}
                        <span class="comment-video-count">${group.comments.length} komentarzy</span>
                        ${groupUrl ? `<a href="${esc(groupUrl)}" target="_blank" rel="noopener noreferrer" class="btn btn-sm comment-open-btn">Otwórz</a>` : ''}
                    </div>`;

                group.comments.forEach(c => {
                    const statusCls = c.reply_status === 'sent' ? 'sent' : c.reply_status === 'failed' ? 'failed' :
                                      c.reply_status === 'draft' || c.reply_status === 'edited' ? 'draft' : 'none';
                    const statusLabel = {none: '', draft: 'Wersja robocza', edited: 'Edytowano', sending: 'Wysyłanie...', sent: 'Wysłano', failed: 'Błąd'}[c.reply_status] || '';
                    const date = c.comment_date ? new Date(c.comment_date).toLocaleDateString('pl-PL', {day:'numeric',month:'short',year:'numeric'}) : '';

                    const videoFullUrl = safeUrl(fixGroupUrl(c.video_url, c.platform));
                    let commentLink = '';
                    if (c.platform === 'youtube' && videoFullUrl && c.platform_comment_id) {
                        commentLink = videoFullUrl + '&lc=' + encodeURIComponent(c.platform_comment_id);
                    } else if (c.platform === 'facebook' && c.platform_comment_id) {
                        commentLink = 'https://www.facebook.com/' + encodeURIComponent(c.platform_comment_id);
                    } else if (c.platform === 'x' && c.platform_comment_id) {
                        commentLink = 'https://x.com/i/web/status/' + encodeURIComponent(c.platform_comment_id);
                    } else if (videoFullUrl) {
                        commentLink = videoFullUrl;
                    }
                    const profileUrl = safeUrl(c.commenter_profile_url);

                    html += `<div class="comment-card" data-id="${c.id}">
                        <div class="comment-header">
                            <strong class="comment-author">${profileUrl ? `<a href="${esc(profileUrl)}" target="_blank" rel="noopener noreferrer">${esc(c.commenter_name)}</a>` : esc(c.commenter_name)}</strong>
                            <span class="comment-date">${date}</span>
                            ${c.like_count ? `<span class="comment-likes">${c.like_count}</span>` : ''}
                            ${commentLink ? `<a href="${esc(commentLink)}" target="_blank" rel="noopener noreferrer" class="comment-direct-link" title="Zobacz komentarz na platformie">link</a>` : ''}
                            ${c.has_owner_reply && c.reply_status === 'none' ? '<span class="comment-replied-ext">Odpowiedziano</span>' : ''}
                            ${statusLabel ? `<span class="reply-status-badge ${statusCls}">${statusLabel}</span>` : ''}
                        </div>
                        <div class="comment-text">${esc(c.comment_text)}</div>
                        <div class="comment-reply-area">
                            <textarea class="comment-reply-input" id="reply-${c.id}" placeholder="Napisz odpowiedź...">${esc(c.reply_text || '')}</textarea>
                            <div class="comment-reply-actions">
                                <button class="btn btn-sm" onclick="saveReply(${c.id})">Zapisz</button>
                                <button class="btn btn-sm" onclick="generateSingleReply(${c.id})" ${!hasAI ? 'disabled' : ''}>AI</button>
                                <button class="btn btn-success btn-sm" id="send-reply-btn-${c.id}" onclick="sendSingleReply(${c.id})" ${!c.reply_text || c.reply_status === 'sent' ? 'disabled' : ''}>${c.reply_status === 'sent' ? 'Wysłano' : 'Wyślij'}</button>
                                ${c.reply_error ? `<span class="reply-error" title="${esc(c.reply_error)}">Błąd</span>` : ''}
                            </div>
                        </div>
                    </div>`;
                });

                html += `</div>`;
            }
        }

        html += `</div>`;
        container.innerHTML = html;
    } catch (e) {
        container.innerHTML = `<div class="tab-content active"><p style="color:var(--red)">Błąd: ${esc(e.message)}</p></div>`;
    }
}

async function fetchComments() {
    try {
        toast('Pobieranie komentarzy...', 'info');
        const { job_id } = await api('POST', `/accounts/${currentAccountId}/comments/fetch`);
        pollJob(job_id, (job) => { toast(job.progress || 'Komentarze pobrane', 'success'); switchTab('comments'); });
    } catch (e) { toast('Błąd: ' + e.message, 'error'); }
}

function pollJob(jobId, onDone) {
    const poll = async () => {
        try {
            const job = await api('GET', `/jobs/${jobId}`);
            if (job.status === 'done') { onDone(job); return; }
            if (job.status === 'failed') { toast(job.progress || 'Błąd', 'error'); return; }
            setTimeout(poll, 1500);
        } catch (e) { toast('Błąd pollowania: ' + e.message, 'error'); }
    };
    poll();
}

async function saveReply(commentId) {
    const text = document.getElementById(`reply-${commentId}`).value.trim();
    if (!text) return;
    try {
        await api('PUT', `/comments/${commentId}`, { reply_text: text });
        toast('Zapisano', 'success');
    } catch (e) { toast('Błąd: ' + e.message, 'error'); }
}

async function sendSingleReply(commentId) {
    const btn = document.getElementById(`send-reply-btn-${commentId}`);
    if (btn) { btn.disabled = true; btn.textContent = 'Wysy\u0142anie...'; }
    const text = document.getElementById(`reply-${commentId}`)?.value?.trim();
    if (text) await saveReply(commentId);
    try {
        await api('POST', `/comments/${commentId}/send`);
        toast('Wys\u0142ano', 'success');
        if (commentsFilter !== 'all' && commentsFilter !== 'sent') {
            const card = document.querySelector(`.comment-card[data-id="${commentId}"]`);
            const group = card?.closest('.comment-group');
            if (card) card.remove();
            if (group && !group.querySelector('.comment-card')) group.remove();
        } else {
            if (btn) btn.textContent = 'Wys\u0142ano';
        }
    } catch (e) {
        if (btn) { btn.disabled = false; btn.textContent = 'Wy\u015blij'; }
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

async function generateSingleReply(commentId) {
    try {
        toast('Generowanie...', 'info');
        const { job_id } = await api('POST', `/accounts/${currentAccountId}/comments/generate-replies`, { comment_ids: [commentId] });
        pollJob(job_id, () => { toast('Wygenerowano', 'success'); switchTab('comments'); });
    } catch (e) { toast('Błąd: ' + e.message, 'error'); }
}

async function generateAllReplies() {
    try {
        toast('Generowanie odpowiedzi AI...', 'info');
        const { job_id, target_count } = await api('POST', `/accounts/${currentAccountId}/comments/generate-replies`, {});
        toast(`Generowanie ${target_count} odpowiedzi...`, 'info');
        pollJob(job_id, (job) => { toast(job.progress, 'success'); switchTab('comments'); });
    } catch (e) { toast('Błąd: ' + e.message, 'error'); }
}

async function sendAllReplies() {
    if (!confirm('Wysłać wszystkie wersje robocze?')) return;
    try {
        const { job_id, pending } = await api('POST', `/accounts/${currentAccountId}/comments/send-all`, {});
        toast(`Wysyłanie ${pending} odpowiedzi...`, 'info');
        pollJob(job_id, (job) => { toast(job.progress, 'success'); switchTab('comments'); });
    } catch (e) { toast('Błąd: ' + e.message, 'error'); }
}

async function exportComments() {
    try {
        const data = await api('GET', `/accounts/${currentAccountId}/comments/export?filter=${commentsFilter}`);
        const blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json' });
        const blobUrl = URL.createObjectURL(blob);
        const a = document.createElement('a');
        a.href = blobUrl;
        a.download = `comments_${currentAccountId}_${new Date().toISOString().slice(0,10)}.json`;
        a.click();
        setTimeout(() => URL.revokeObjectURL(blobUrl), 1000);
        toast(`Wyeksportowano ${data.count} komentarzy`, 'success');
    } catch (e) { toast('Błąd: ' + e.message, 'error'); }
}

async function importComments(event) {
    const file = event.target.files[0];
    if (!file) return;
    try {
        const text = await file.text();
        const data = JSON.parse(text);
        const result = await api('POST', `/accounts/${currentAccountId}/comments/import`, data);
        toast(`Zaimportowano ${result.updated} odpowiedzi (pominięto ${result.skipped})`, 'success');
        switchTab('comments');
    } catch (e) { toast('Błąd importu: ' + e.message, 'error'); }
    event.target.value = '';
}

async function showAISettingsModal() {
    const [aiSettings, models, tones, currentTone] = await Promise.all([
        api('GET', '/ai-settings').catch(() => ({})),
        api('GET', '/ai-models').catch(() => ({})),
        api('GET', '/ai-tones').catch(() => ({})),
        api('GET', `/accounts/${currentAccountId}/comment-tone`).catch(() => ({ tone_preset: 'friendly', custom_tone: '' })),
    ]);

    const providerOptions = ['anthropic', 'openai', 'google'].map(p =>
        `<option value="${p}" ${aiSettings.provider === p ? 'selected' : ''}>${p === 'anthropic' ? 'Anthropic (Claude)' : p === 'openai' ? 'OpenAI (GPT)' : 'Google (Gemini)'}</option>`
    ).join('');

    const toneOptions = Object.entries(tones).map(([k, v]) =>
        `<option value="${k}" ${currentTone.tone_preset === k ? 'selected' : ''}>${k.charAt(0).toUpperCase() + k.slice(1)}</option>`
    ).join('') + `<option value="custom" ${currentTone.tone_preset === 'custom' ? 'selected' : ''}>Niestandardowy</option>`;

    document.getElementById('ai-settings-overlay')?.remove();
    const overlay = document.createElement('div');
    overlay.id = 'ai-settings-overlay';
    overlay.className = 'modal-overlay active';
    overlay.onclick = (e) => { if (e.target === overlay) overlay.remove(); };
    overlay.innerHTML = `<div class="modal ai-settings-modal" style="padding:20px">
        <h3>Ustawienia AI</h3>
        <div class="form-group">
            <label>Dostawca AI</label>
            <select id="ai-provider" onchange="updateModelList()">${providerOptions}</select>
        </div>
        <div class="form-group">
            <label>Klucz API</label>
            <input type="password" id="ai-api-key" placeholder="${aiSettings.api_key === '***configured***' ? 'Skonfigurowany (wpisz nowy aby zmienić)' : 'Wklej klucz API'}" value="">
        </div>
        <div class="form-group">
            <label>Model</label>
            <select id="ai-model"></select>
        </div>
        <hr>
        <h4>Ton odpowiedzi (${esc(accounts.find(a => a.id === currentAccountId)?.name || '')})</h4>
        <div class="form-group">
            <label>Predefiniowany styl</label>
            <select id="ai-tone" onchange="document.getElementById('ai-custom-tone').style.display = this.value === 'custom' ? 'block' : 'none'">${toneOptions}</select>
        </div>
        <div class="form-group">
            <textarea id="ai-custom-tone" placeholder="Opisz własny styl odpowiedzi..." style="display:${currentTone.tone_preset === 'custom' ? 'block' : 'none'}">${esc(currentTone.custom_tone || '')}</textarea>
        </div>
        <div class="modal-actions" style="display:flex;justify-content:flex-end;gap:8px;margin-top:16px">
            <button class="btn" onclick="document.getElementById('ai-settings-overlay')?.remove()">Anuluj</button>
            <button class="btn btn-success" onclick="saveAISettings()">Zapisz</button>
        </div>
    </div>`;
    document.body.appendChild(overlay);

    // Store models data globally for the modal
    window._aiModels = models;
    window._aiExistingProvider = aiSettings.provider || '';
    updateModelList();

    function updateModelList() {
        const prov = document.getElementById('ai-provider').value;
        const sel = document.getElementById('ai-model');
        const provModels = window._aiModels[prov] || [];
        sel.innerHTML = provModels.map(m =>
            `<option value="${esc(m.id)}" ${aiSettings.model_name === m.id ? 'selected' : ''}>${esc(m.name)}</option>`
        ).join('');
    }
    window.updateModelList = updateModelList;
}

async function saveAISettings() {
    try {
        const provider = document.getElementById('ai-provider').value;
        const apiKey = document.getElementById('ai-api-key').value.trim();
        const model = document.getElementById('ai-model').value;
        const tone = document.getElementById('ai-tone').value;
        const customTone = document.getElementById('ai-custom-tone').value;

        // Save AI settings (API key optional when switching model on an already configured provider)
        if (apiKey || (model && window._aiExistingProvider === provider)) {
            const payload = { provider, model_name: model };
            if (apiKey) payload.api_key = apiKey;
            await api('PUT', '/ai-settings', payload);
        }

        // Save tone for current account
        await api('PUT', `/accounts/${currentAccountId}/comment-tone`, {
            tone_preset: tone, custom_tone: customTone,
        });

        document.getElementById('ai-settings-overlay')?.remove();
        toast('Ustawienia AI zapisane', 'success');
        if (currentTab === 'comments') {
            switchTab('comments');
        }
    } catch (e) { toast('B\u0142\u0105d: ' + e.message, 'error'); }
}

// ── Drag & Drop Reorder ─────────────────────────────────────────────

let draggedId = null;

function dragStart(e) {
    draggedId = parseInt(e.currentTarget.dataset.id);
    e.currentTarget.classList.add('dragging');
    e.dataTransfer.effectAllowed = 'move';
}

function dragOver(e) {
    e.preventDefault();
    e.dataTransfer.dropEffect = 'move';
    const card = e.currentTarget;
    if (parseInt(card.dataset.id) !== draggedId) {
        card.classList.add('drag-over');
    }
}

function dragLeave(e) {
    e.currentTarget.classList.remove('drag-over');
}

function dragEnd(e) {
    e.currentTarget.classList.remove('dragging');
    document.querySelectorAll('.drag-over').forEach(el => el.classList.remove('drag-over'));
}

async function drop(e) {
    e.preventDefault();
    const targetId = parseInt(e.currentTarget.dataset.id);
    e.currentTarget.classList.remove('drag-over');

    if (draggedId === targetId) return;

    try {
        const videos = await api('GET', `/accounts/${currentAccountId}/videos?status=queued`);
        const ids = videos.map(v => v.id);
        const fromIdx = ids.indexOf(draggedId);
        const toIdx = ids.indexOf(targetId);
        if (fromIdx === -1 || toIdx === -1) return;
        ids.splice(fromIdx, 1);
        ids.splice(toIdx, 0, draggedId);
        await api('POST', `/accounts/${currentAccountId}/videos/reorder`, { video_ids: ids });
        switchTab('queue');
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

// ── Modals ──────────────────────────────────────────────────────────

function showModal(title, bodyHtml, footerHtml = '') {
    const overlay = document.getElementById('modal-overlay');
    document.getElementById('modal-title').textContent = title;
    document.getElementById('modal-body').innerHTML = bodyHtml;
    document.getElementById('modal-footer').innerHTML = footerHtml;
    overlay.classList.add('active');
}

function closeModal() {
    document.getElementById('modal-overlay').classList.remove('active');
}

function showConfirmModal(message, onConfirm) {
    showModal('Potwierd\u017a', `
        <div class="confirm-dialog">
            <p>${esc(message)}</p>
            <div class="btn-row">
                <button class="btn" onclick="closeModal()">Anuluj</button>
                <button class="btn btn-danger" id="confirm-btn">Tak, usu\u0144</button>
            </div>
        </div>`);
    document.getElementById('confirm-btn').onclick = () => { closeModal(); onConfirm(); };
}

// ── Edit Video Modal ────────────────────────────────────────────────

async function showEditVideoModal(videoId) {
    try {
        const video = await api('GET', `/videos/${videoId}`);
        const acc = accounts.find(a => a.id === video.account_id);
        const accType = acc?.type || 'instagram_facebook';

        let body = `<div class="form-group">
            <label>Tytu\u0142</label>
            <input type="text" id="edit-title" value="${esc(video.title || '')}">
        </div>`;

        if (accType === 'youtube') {
            const parsedTags = (() => {
                try {
                    const p = JSON.parse(video.yt_tags || '[]');
                    return Array.isArray(p) ? p.join(', ') : '';
                } catch { return ''; }
            })();
            body += `<div class="form-group">
                <label>Tytu\u0142 YouTube</label>
                <input type="text" id="edit-yt-title" value="${esc(video.yt_title || '')}">
            </div>
            <div class="form-group">
                <label>Opis YouTube</label>
                <textarea id="edit-yt-desc" rows="6">${esc(video.yt_description || '')}</textarea>
            </div>
            <div class="form-group">
                <label>Tagi</label>
                <input type="text" id="edit-yt-tags" value="${esc(parsedTags)}">
            </div>
            <div class="form-group">
                <label>Prywatno\u015b\u0107</label>
                <select id="edit-yt-privacy">
                    <option value="public" ${video.yt_privacy === 'public' ? 'selected' : ''}>Publiczny</option>
                    <option value="unlisted" ${video.yt_privacy === 'unlisted' ? 'selected' : ''}>Niepubliczny</option>
                    <option value="private" ${video.yt_privacy === 'private' ? 'selected' : ''}>Prywatny</option>
                </select>
            </div>
            <div class="form-group">
                <label>Typ</label>
                <select id="edit-type">
                    <option value="short" ${video.video_type === 'short' ? 'selected' : ''}>Short</option>
                    <option value="video" ${video.video_type === 'video' ? 'selected' : ''}>Film</option>
                </select>
            </div>`;
        } else if (accType === 'tiktok') {
            body += `<div class="form-group">
                <label>Opis TikTok (caption)</label>
                <textarea id="edit-caption" rows="6" maxlength="2200" data-max="2200">${esc(video.caption || '')}</textarea>
                <div class="char-count" id="edit-char-count">${(video.caption || '').length} / 2200</div>
            </div>
            <div class="form-group">
                <label>Prywatno\u015b\u0107 TikTok</label>
                <select id="edit-tt-privacy">
                    <option value="" ${!video.tt_privacy_level ? 'selected' : ''}>Domy\u015blne konta (${esc(acc?.tt_privacy_level || 'PUBLIC_TO_EVERYONE')})</option>
                    <option value="PUBLIC_TO_EVERYONE" ${video.tt_privacy_level === 'PUBLIC_TO_EVERYONE' ? 'selected' : ''}>Publiczny (PUBLIC_TO_EVERYONE)</option>
                    <option value="MUTUAL_FOLLOW_FRIENDS" ${video.tt_privacy_level === 'MUTUAL_FOLLOW_FRIENDS' ? 'selected' : ''}>Znajomi (MUTUAL_FOLLOW_FRIENDS)</option>
                    <option value="FOLLOWER_OF_CREATOR" ${video.tt_privacy_level === 'FOLLOWER_OF_CREATOR' ? 'selected' : ''}>Obserwuj\u0105cy (FOLLOWER_OF_CREATOR)</option>
                    <option value="SELF_ONLY" ${video.tt_privacy_level === 'SELF_ONLY' ? 'selected' : ''}>Tylko ja (SELF_ONLY)</option>
                </select>
            </div>
            <div class="form-group">
                <label>Typ</label>
                <select id="edit-type">
                    <option value="video" ${video.video_type === 'video' ? 'selected' : ''}>Film (TikTok)</option>
                    <option value="short" ${video.video_type === 'short' ? 'selected' : ''}>Short</option>
                </select>
            </div>`;
        } else if (accType === 'linkedin') {
            body += `<div class="form-group">
                <label>Tre\u015b\u0107 posta LinkedIn</label>
                <textarea id="edit-caption" rows="6" maxlength="3000" data-max="3000">${esc(video.caption || '')}</textarea>
                <div class="char-count" id="edit-char-count">${(video.caption || '').length} / 3000</div>
            </div>
            <div class="form-group">
                <label>Typ</label>
                <select id="edit-type">
                    <option value="video" ${video.video_type === 'video' ? 'selected' : ''}>Film (LinkedIn)</option>
                </select>
            </div>`;
        } else if (accType === 'x') {
            const xMax = acc?.x_long_posts ? 25000 : 280;
            body += `<div class="form-group">
                <label>Tre\u015b\u0107 posta X (Twitter)</label>
                <textarea id="edit-caption" rows="5" maxlength="${xMax}" data-max="${xMax}">${esc(video.caption || '')}</textarea>
                <div class="char-count" id="edit-char-count">${(video.caption || '').length} / ${xMax}</div>
            </div>
            <div class="form-group">
                <label>Typ</label>
                <select id="edit-type">
                    <option value="video" ${video.video_type === 'video' ? 'selected' : ''}>Film (X)</option>
                </select>
            </div>`;
        } else {
            body += `<div class="form-group">
                <label>Publikuj na</label>
                <div class="platform-toggles">
                    <label class="platform-toggle">
                        <input type="checkbox" id="edit-target-ig" ${video.target_ig !== 0 ? 'checked' : ''}>
                        Instagram
                    </label>
                    <label class="platform-toggle">
                        <input type="checkbox" id="edit-target-fb" ${video.target_fb !== 0 ? 'checked' : ''}>
                        Facebook
                    </label>
                </div>
            </div>
            <div class="form-group">
                <label>Rolka pr\u00f3bna (Trial Reel)</label>
                <select id="edit-is-trial">
                    <option value="" ${video.is_trial === null || video.is_trial === undefined ? 'selected' : ''}>Domy\u015blne konta (${acc?.ig_trial_reels ? 'pr\u00f3bna' : 'zwyk\u0142a'})</option>
                    <option value="1" ${video.is_trial === 1 ? 'selected' : ''}>Tak (rolka pr\u00f3bna)</option>
                    <option value="0" ${video.is_trial === 0 ? 'selected' : ''}>Nie (zwyk\u0142a rolka)</option>
                </select>
            </div>
            <div class="form-group">
                <label>Opis Instagram (caption)</label>
                <textarea id="edit-caption" rows="6" maxlength="2200" data-max="2200">${esc(video.caption || '')}</textarea>
                <div class="char-count" id="edit-char-count">${(video.caption || '').length} / 2200</div>
            </div>
            <div class="form-group">
                <label>Tytu\u0142 / Opis Facebook <span style="color:var(--text-muted)">(osobny, je\u015bli inny ni\u017c IG)</span></label>
                <textarea id="edit-fb-title" rows="4" placeholder="Je\u015bli puste, u\u017cyje opisu z Instagrama">${esc(video.fb_title || '')}</textarea>
            </div>
            <div class="form-group">
                <label>Typ</label>
                <select id="edit-type">
                    <option value="reel" ${video.video_type === 'reel' ? 'selected' : ''}>Reel</option>
                    <option value="story" ${video.video_type === 'story' ? 'selected' : ''}>Story</option>
                </select>
            </div>`;
        }

        // Source film + FB comment (only meaningful for IG+FB reels — comment is posted on FB)
        if (accType === 'instagram_facebook') {
            let filmsForSelect = [];
            try { filmsForSelect = await api('GET', '/films/for-select'); } catch {}
            const filmOptions = ['<option value="">-- nie powi\u0105zany z d\u0142ugim filmem --</option>']
                .concat(filmsForSelect.map(f =>
                    `<option value="${f.id}" ${f.id === video.source_film_id ? 'selected' : ''}>${esc(f.title)}${f.fb_permalink ? ' [FB \u2713]' : ' [brak FB linku]'}</option>`
                )).join('');
            body += `<hr style="margin:16px 0;border-color:var(--border)">
            <div class="form-group">
                <label>\u{1F3AC} Powi\u0105zany d\u0142ugi film (komentarz pod rolk\u0105 na FB)</label>
                <select id="edit-source-film">${filmOptions}</select>
                <div style="font-size:11px;color:var(--text-dim);margin-top:4px">
                    Po opublikowaniu rolki na FB system doda komentarz z linkiem do pe\u0142nego filmu.
                </div>
            </div>
            <div class="form-group">
                <label>Komentarz pod rolk\u0105 na FB
                    <button class="btn btn-sm" type="button" onclick="generateFilmCommentForEdit(${videoId})" style="margin-left:8px">\u2728 Generuj AI</button>
                </label>
                <textarea id="edit-fb-comment" rows="3" placeholder="Komentarz, kt\u00f3ry pojawi si\u0119 pod rolk\u0105 na FB. Pusty = nie b\u0119dzie komentarza.">${esc(video.fb_comment_text || '')}</textarea>
                ${video.fb_comment_posted ? '<div style="color:var(--green);font-size:11px;margin-top:4px">\u2713 Komentarz ju\u017c opublikowany</div>' : ''}
                ${video.fb_comment_error ? `<div style="color:var(--red);font-size:11px;margin-top:4px">B\u0142\u0105d publikacji komentarza: ${esc(video.fb_comment_error)}</div>` : ''}
            </div>`;
        }

        body += `<div class="form-group">
            <label>Plik</label>
            <div style="font-family:var(--font-mono);font-size:12px;color:var(--text-dim)">${esc(video.filename)} \u2022 ${fmtSize(video.file_size || 0)}</div>
        </div>`;

        showModal('Edytuj film', body,
            `<button class="btn" onclick="closeModal()">Anuluj</button>
             <button class="btn btn-primary" onclick="saveVideoEdit(${videoId})">Zapisz</button>`);

        // Char counter
        const captionEl = document.getElementById('edit-caption');
        if (captionEl) {
            const maxLen = parseInt(captionEl.dataset.max || '2200', 10);
            captionEl.addEventListener('input', () => {
                const c = captionEl.value.length;
                const counter = document.getElementById('edit-char-count');
                counter.textContent = `${c} / ${maxLen}`;
                counter.classList.toggle('over', c > maxLen);
            });
        }
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

async function saveVideoEdit(videoId) {
    const data = {};
    const title = document.getElementById('edit-title')?.value;
    if (title !== undefined) data.title = title;

    const caption = document.getElementById('edit-caption')?.value;
    if (caption !== undefined) data.caption = caption;

    const type = document.getElementById('edit-type')?.value;
    if (type) data.video_type = type;

    const ytTitle = document.getElementById('edit-yt-title')?.value;
    if (ytTitle !== undefined) data.yt_title = ytTitle;

    const ytDesc = document.getElementById('edit-yt-desc')?.value;
    if (ytDesc !== undefined) data.yt_description = ytDesc;

    const ytTags = document.getElementById('edit-yt-tags')?.value;
    if (ytTags !== undefined) data.yt_tags = ytTags.split(',').map(t => t.trim()).filter(Boolean);

    const ytPrivacy = document.getElementById('edit-yt-privacy')?.value;
    if (ytPrivacy) data.yt_privacy = ytPrivacy;

    // TikTok per-video privacy override
    const ttPrivacy = document.getElementById('edit-tt-privacy');
    if (ttPrivacy) {
        data.tt_privacy_level = ttPrivacy.value || null;
    }

    // IG+FB platform targeting
    const targetIg = document.getElementById('edit-target-ig');
    if (targetIg) data.target_ig = targetIg.checked;
    const targetFb = document.getElementById('edit-target-fb');
    if (targetFb) data.target_fb = targetFb.checked;
    const fbTitle = document.getElementById('edit-fb-title');
    if (fbTitle) data.fb_title = fbTitle.value;
    const isTrial = document.getElementById('edit-is-trial');
    if (isTrial) {
        data.is_trial = isTrial.value === '' ? null : isTrial.value === '1';
    }

    const sourceFilm = document.getElementById('edit-source-film');
    if (sourceFilm) data.source_film_id = sourceFilm.value ? parseInt(sourceFilm.value) : null;
    const fbComment = document.getElementById('edit-fb-comment');
    if (fbComment) data.fb_comment_text = fbComment.value;

    try {
        await api('PUT', `/videos/${videoId}`, data);
        closeModal();
        toast('Film zaktualizowany', 'success');
        switchTab(currentTab);
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

async function generateFilmCommentForEdit(videoId) {
    const sourceFilm = document.getElementById('edit-source-film');
    const fbComment = document.getElementById('edit-fb-comment');
    if (!sourceFilm || !fbComment) return;
    if (!sourceFilm.value) {
        toast('Najpierw wybierz powi\u0105zany d\u0142ugi film', 'error');
        return;
    }
    // Persist the source film selection first so the API has it
    try {
        await api('PUT', `/videos/${videoId}`, { source_film_id: parseInt(sourceFilm.value) });
        toast('Generuj\u0119 komentarz...', 'info');
        const res = await api('POST', `/videos/${videoId}/generate-film-comment`);
        fbComment.value = res.fb_comment_text || '';
        toast('Komentarz wygenerowany', 'success');
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

// ── Add Account Modal ───────────────────────────────────────────────

function showAddAccountModal() {
    const body = `
        <div class="form-group">
            <label>Typ konta</label>
            <select id="new-acc-type" onchange="toggleAccountFields()">
                <option value="instagram_facebook">Instagram + Facebook</option>
                <option value="youtube">YouTube</option>
                <option value="tiktok">TikTok</option>
                <option value="linkedin">LinkedIn</option>
                <option value="x">X (Twitter)</option>
            </select>
        </div>
        <div class="form-group">
            <label>Nazwa</label>
            <input type="text" id="new-acc-name" placeholder="np. Moja Marka">
        </div>
        <div id="igfb-fields">
            <div class="form-group">
                <label>Facebook Page Access Token <span style="color:var(--text-muted)">(opcjonalnie)</span></label>
                <input type="password" id="new-acc-fb-token" placeholder="EAAx...">
                <div class="form-hint">Mo\u017cesz doda\u0107 token p\u00f3\u017aniej w Ustawieniach konta. Je\u015bli podasz teraz, aplikacja automatycznie pobierze ID strony i konto IG.</div>
            </div>
        </div>
        <div id="yt-fields" style="display:none">
            <div class="form-group">
                <label>Google OAuth Client ID <span style="color:var(--text-muted)">(opcjonalnie)</span></label>
                <input type="text" id="new-acc-yt-client" placeholder="xxxx.apps.googleusercontent.com">
            </div>
            <div class="form-group">
                <label>Client Secret</label>
                <input type="password" id="new-acc-yt-secret" placeholder="GOCSPX-...">
            </div>
            <div class="form-group">
                <label>Refresh Token</label>
                <input type="password" id="new-acc-yt-refresh" placeholder="1//...">
                <div class="form-hint">Mo\u017cesz skonfigurowa\u0107 i autoryzowa\u0107 p\u00f3\u017aniej w Ustawieniach.</div>
            </div>
        </div>
        <div id="tt-fields" style="display:none">
            <div class="form-group">
                <label>TikTok Client Key <span style="color:var(--text-muted)">(opcjonalnie)</span></label>
                <input type="text" id="new-acc-tt-key" placeholder="aw...">
            </div>
            <div class="form-group">
                <label>TikTok Client Secret</label>
                <input type="password" id="new-acc-tt-secret" placeholder="Client Secret">
            </div>
            <div class="form-group">
                <label>Access Token <span style="color:var(--text-muted)">(lub autoryzuj przez OAuth w Ustawieniach)</span></label>
                <input type="password" id="new-acc-tt-access" placeholder="act....">
            </div>
            <div class="form-group">
                <label>Domy\u015blna prywatno\u015b\u0107</label>
                <select id="new-acc-tt-privacy">
                    <option value="PUBLIC_TO_EVERYONE">Publiczny (PUBLIC_TO_EVERYONE)</option>
                    <option value="MUTUAL_FOLLOW_FRIENDS">Znajomi (MUTUAL_FOLLOW_FRIENDS)</option>
                    <option value="FOLLOWER_OF_CREATOR">Obserwuj\u0105cy (FOLLOWER_OF_CREATOR)</option>
                    <option value="SELF_ONLY">Tylko ja (SELF_ONLY)</option>
                </select>
            </div>
        </div>
        <div id="li-fields" style="display:none">
            <div class="form-group">
                <label>LinkedIn Client ID <span style="color:var(--text-muted)">(opcjonalnie)</span></label>
                <input type="text" id="new-acc-li-client" placeholder="Client ID">
            </div>
            <div class="form-group">
                <label>LinkedIn Client Secret</label>
                <input type="password" id="new-acc-li-secret" placeholder="Client Secret">
            </div>
            <div class="form-group">
                <label>Access Token <span style="color:var(--text-muted)">(lub autoryzuj przez OAuth w Ustawieniach)</span></label>
                <input type="password" id="new-acc-li-access" placeholder="AQV...">
            </div>
            <div class="form-group">
                <label>Organization URN <span style="color:var(--text-muted)">(opcjonalnie \u2014 zostaw puste dla profilu osobistego)</span></label>
                <input type="text" id="new-acc-li-org" placeholder="urn:li:organization:12345678">
            </div>
        </div>
        <div id="x-fields" style="display:none">
            <div class="form-group">
                <label>X OAuth 2.0 Client ID <span style="color:var(--text-muted)">(opcjonalnie)</span></label>
                <input type="text" id="new-acc-x-client" placeholder="Client ID">
            </div>
            <div class="form-group">
                <label>X Client Secret <span style="color:var(--text-muted)">(opcjonalnie dla aplikacji PKCE)</span></label>
                <input type="password" id="new-acc-x-secret" placeholder="Client Secret">
            </div>
            <div class="form-group">
                <label>Access Token <span style="color:var(--text-muted)">(lub autoryzuj przez OAuth w Ustawieniach)</span></label>
                <input type="password" id="new-acc-x-access" placeholder="Access Token">
            </div>
            <div class="form-group">
                <label class="platform-toggle">
                    <input type="checkbox" id="new-acc-x-long-posts">
                    X Premium (d\u0142ugie posty do 25 000 znak\u00f3w)
                </label>
            </div>
        </div>`;

    showModal('Dodaj konto', body,
        `<button class="btn" onclick="closeModal()">Anuluj</button>
         <button class="btn btn-primary" onclick="createAccount()">Dodaj</button>`);
}

function toggleAccountFields() {
    const type = document.getElementById('new-acc-type').value;
    document.getElementById('igfb-fields').style.display = type === 'instagram_facebook' ? 'block' : 'none';
    document.getElementById('yt-fields').style.display = type === 'youtube' ? 'block' : 'none';
    document.getElementById('tt-fields').style.display = type === 'tiktok' ? 'block' : 'none';
    document.getElementById('li-fields').style.display = type === 'linkedin' ? 'block' : 'none';
    document.getElementById('x-fields').style.display = type === 'x' ? 'block' : 'none';
}

async function createAccount() {
    const type = document.getElementById('new-acc-type').value;
    const name = document.getElementById('new-acc-name').value.trim();
    if (!name) { toast('Podaj nazw\u0119 konta', 'error'); return; }

    const data = { name, type };
    if (type === 'instagram_facebook') {
        const token = document.getElementById('new-acc-fb-token').value.trim();
        if (token) data.fb_access_token = token;
    } else if (type === 'youtube') {
        const clientId = document.getElementById('new-acc-yt-client').value.trim();
        const secret = document.getElementById('new-acc-yt-secret').value.trim();
        const refresh = document.getElementById('new-acc-yt-refresh').value.trim();
        if (clientId) data.yt_client_id = clientId;
        if (secret) data.yt_client_secret = secret;
        if (refresh) data.yt_refresh_token = refresh;
    } else if (type === 'tiktok') {
        const key = document.getElementById('new-acc-tt-key').value.trim();
        const secret = document.getElementById('new-acc-tt-secret').value.trim();
        const access = document.getElementById('new-acc-tt-access').value.trim();
        const privacy = document.getElementById('new-acc-tt-privacy').value;
        if (key) data.tt_client_key = key;
        if (secret) data.tt_client_secret = secret;
        if (access) data.tt_access_token = access;
        if (privacy) data.tt_privacy_level = privacy;
    } else if (type === 'linkedin') {
        const clientId = document.getElementById('new-acc-li-client').value.trim();
        const secret = document.getElementById('new-acc-li-secret').value.trim();
        const access = document.getElementById('new-acc-li-access').value.trim();
        const orgUrn = document.getElementById('new-acc-li-org').value.trim();
        if (clientId) data.li_client_id = clientId;
        if (secret) data.li_client_secret = secret;
        if (access) data.li_access_token = access;
        if (orgUrn) data.li_organization_urn = orgUrn;
    } else if (type === 'x') {
        const clientId = document.getElementById('new-acc-x-client').value.trim();
        const secret = document.getElementById('new-acc-x-secret').value.trim();
        const access = document.getElementById('new-acc-x-access').value.trim();
        if (clientId) data.x_client_id = clientId;
        if (secret) data.x_client_secret = secret;
        if (access) data.x_access_token = access;
        data.x_long_posts = document.getElementById('new-acc-x-long-posts')?.checked ?? false;
    }

    try {
        const acc = await api('POST', '/accounts', data);
        closeModal();
        toast(`Konto "${name}" dodane`, 'success');
        currentAccountId = acc.id;
        await loadAccounts();
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

// ── Account Actions ─────────────────────────────────────────────────

async function refreshAccount(accountId) {
    try {
        await api('POST', `/accounts/${accountId}/refresh`);
        toast('Dane od\u015bwie\u017cone', 'success');
        await loadAccounts();
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

function confirmDeleteAccount(accountId) {
    const acc = accounts.find(a => a.id === accountId);
    showConfirmModal(`Usun\u0105\u0107 konto "${acc?.name}"? Wszystkie filmy zostan\u0105 usuni\u0119te!`, async () => {
        try {
            await api('DELETE', `/accounts/${accountId}`);
            toast('Konto usuni\u0119te', 'success');
            currentAccountId = null;
            await loadAccounts();
        } catch (e) {
            toast('B\u0142\u0105d: ' + e.message, 'error');
        }
    });
}

// ── Platform OAuth & Sync ──────────────────────────────────────────

async function startPlatformOAuth(provider, accountId, extraQuery = '') {
    const labels = { youtube: 'Google', tiktok: 'TikTok', linkedin: 'LinkedIn', x: 'X' };
    try {
        const result = await api('GET', `/${provider}/oauth/start?account_id=${accountId}${extraQuery}`);
        if (result.url) {
            toast(`Przekierowanie do ${labels[provider] || provider}...`, 'info');
            window.open(result.url, '_self');
        }
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

async function startYouTubeOAuth(accountId) {
    return startPlatformOAuth('youtube', accountId);
}

async function startLinkedInOAuth(accountId) {
    const includeOrg = document.getElementById('li-oauth-include-org')?.checked ? '&include_org=true' : '';
    return startPlatformOAuth('linkedin', accountId, includeOrg);
}

async function syncPublished(accountId) {
    try {
        toast('Synchronizacja...', 'info');
        const result = await api('POST', `/accounts/${accountId}/sync-published`);
        if (result.errors?.length) {
            toast(`Zsynchronizowano ${result.synced} film\u00f3w, b\u0142\u0119dy: ${result.errors.join('; ')}`, 'error');
        } else {
            toast(`Zsynchronizowano ${result.synced} nowych film\u00f3w (${result.total_on_platform} na platformie)`, 'success');
        }
        await loadAccounts();
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

// ── Utilities ───────────────────────────────────────────────────────

function esc(str) {
    if (!str) return '';
    const div = document.createElement('div');
    div.textContent = String(str);
    return div.innerHTML;
}

function safeUrl(url) {
    if (!url || typeof url !== 'string') return '';
    const trimmed = url.trim();
    if (/^https?:\/\//i.test(trimmed) || trimmed.startsWith('/')) {
        return trimmed;
    }
    return '';
}

function fmtNum(n) {
    if (!n) return '0';
    if (n >= 1000000) return (n / 1000000).toFixed(1) + 'M';
    if (n >= 1000) return (n / 1000).toFixed(1) + 'K';
    return String(n);
}

function fmtSize(bytes) {
    if (!bytes) return '0B';
    if (bytes >= 1073741824) return (bytes / 1073741824).toFixed(1) + 'GB';
    if (bytes >= 1048576) return (bytes / 1048576).toFixed(1) + 'MB';
    if (bytes >= 1024) return (bytes / 1024).toFixed(0) + 'KB';
    return bytes + 'B';
}

function fmtDate(str) {
    if (!str) return '';
    try {
        const d = new Date(str);
        return d.toLocaleDateString('pl-PL', { day: '2-digit', month: '2-digit', year: 'numeric' })
            + ' ' + d.toLocaleTimeString('pl-PL', { hour: '2-digit', minute: '2-digit' });
    } catch { return str; }
}

function fmtDateFull(str) {
    if (!str) return '';
    try {
        const d = new Date(str);
        const days = ['nd', 'pn', 'wt', '\u015br', 'cz', 'pt', 'sb'];
        const day = days[d.getDay()];
        const dd = String(d.getDate()).padStart(2, '0');
        const mm = String(d.getMonth() + 1).padStart(2, '0');
        const hh = String(d.getHours()).padStart(2, '0');
        const mi = String(d.getMinutes()).padStart(2, '0');
        return `${day} ${dd}.${mm} ${hh}:${mi}`;
    } catch { return str; }
}

// ── Init ────────────────────────────────────────────────────────────

document.addEventListener('DOMContentLoaded', () => {
    const saved = localStorage.getItem('smm_token');
    if (saved) {
        TOKEN = saved;
        api('GET', '/stats').then(() => {
            showApp();
            loadAccounts();
            // Handle OAuth success redirect
            const oauthMessages = {
                '#oauth-success': 'YouTube OAuth zako\u0144czony pomy\u015blnie!',
                '#oauth-success-youtube': 'YouTube OAuth zako\u0144czony pomy\u015blnie!',
                '#oauth-success-tiktok': 'TikTok OAuth zako\u0144czony pomy\u015blnie!',
                '#oauth-success-linkedin': 'LinkedIn OAuth zako\u0144czony pomy\u015blnie!',
                '#oauth-success-x': 'X (Twitter) OAuth zako\u0144czony pomy\u015blnie!',
            };
            if (oauthMessages[window.location.hash]) {
                toast(oauthMessages[window.location.hash], 'success');
                window.location.hash = '';
            }
        }).catch(() => showLogin());
    } else {
        showLogin();
    }

    // Close modal on overlay click
    document.getElementById('modal-overlay').addEventListener('click', e => {
        if (e.target === e.currentTarget) closeModal();
    });

    // ESC to close modal (including AI settings overlay)
    document.addEventListener('keydown', e => {
        if (e.key === 'Escape') {
            document.getElementById('ai-settings-overlay')?.remove();
            closeModal();
        }
    });

    // Login on Enter
    document.getElementById('login-password').addEventListener('keydown', e => {
        if (e.key === 'Enter') doLogin();
    });
});


// ── Films Module ──────────────────────────────────────────────────

let filmsTab = 'list'; // 'list', 'upload', 'schedule'
let _filmsData = [];
let _filmsShown = 0;

function filmFileUrl(filmId, filename) {
    return `${API_BASE}/film-file/${filmId}/${encodeURIComponent(filename)}?token=${encodeURIComponent(TOKEN)}`;
}

async function renderFilmsView() {
    const main = document.getElementById('main-content');
    const stats = await api('GET', '/films/stats');

    const igFbAccounts = accounts.filter(a => a.type === 'instagram_facebook');
    const ytAccounts = accounts.filter(a => a.type === 'youtube');

    main.innerHTML = `<div class="account-view">
        <div class="account-header">
            <div class="account-info">
                <div class="account-avatar">\u{1F3AC}</div>
                <div>
                    <h2>Filmy</h2>
                    <div class="account-meta">
                        ${stats.total} film\u00f3w \u2022 ${stats.scheduled} zaplanowanych \u2022 ${stats.published} opublikowanych
                    </div>
                </div>
            </div>
        </div>
        <div class="tabs">
            <button class="tab ${filmsTab === 'list' ? 'active' : ''}" onclick="filmsTab='list';renderFilmsView()">Lista film\u00f3w</button>
            <button class="tab ${filmsTab === 'upload' ? 'active' : ''}" onclick="filmsTab='upload';renderFilmsView()">Dodaj film</button>
            <button class="tab ${filmsTab === 'schedule' ? 'active' : ''}" onclick="filmsTab='schedule';renderFilmsView()">Harmonogram</button>
        </div>
        <div id="films-content"></div>
    </div>`;

    const container = document.getElementById('films-content');
    if (filmsTab === 'upload') {
        await renderFilmUpload(container, igFbAccounts, ytAccounts);
    } else if (filmsTab === 'schedule') {
        await renderFilmSchedule(container, igFbAccounts, ytAccounts);
    } else {
        await renderFilmList(container);
    }
}

async function renderFilmUpload(container, igFbAccounts, ytAccounts) {
    const fbOptions = igFbAccounts.map(a => `<option value="${a.id}">${esc(a.name)}</option>`).join('');
    const ytOptions = ytAccounts.map(a => `<option value="${a.id}">${esc(a.name)}</option>`).join('');

    let schedInfo = '';
    try {
        const [sched, fbScheds] = await Promise.all([
            api('GET', '/films/schedule'),
            api('GET', '/films/schedule/fb').catch(() => []),
        ]);
        const parts = [];
        for (const s of fbScheds) {
            if (s.enabled) {
                const accName = s.account_name || igFbAccounts.find(a => a.id === s.account_id)?.name || '?';
                parts.push(`FB (${esc(accName)}) o ${esc(s.publish_time)}`);
            }
        }
        if (parts.length === 0 && sched.fb_enabled && sched.fb_account_id) {
            const accName = igFbAccounts.find(a => a.id === sched.fb_account_id)?.name || '?';
            parts.push(`FB (${esc(accName)}) o ${esc(sched.fb_publish_time)}`);
        }
        if (sched.yt_enabled && sched.yt_account_id) {
            const accName = ytAccounts.find(a => a.id === sched.yt_account_id)?.name || '?';
            parts.push(`YT (${esc(accName)}) o ${esc(sched.yt_publish_time)}`);
        }
        if (parts.length > 0) {
            schedInfo = `<div class="schedule-hint" style="margin-bottom:16px;padding:10px;background:var(--surface-2);border-radius:var(--radius)">
                Automatyczny harmonogram aktywny: ${parts.join(' \u2022 ')}<br>
                <small>Zostaw pola kont i dat puste, aby u\u017cy\u0107 harmonogramu.</small>
            </div>`;
        }
    } catch (_) {}

    container.innerHTML = `<div class="tab-content active">
        ${schedInfo}
        <form id="film-upload-form" onsubmit="submitFilmUpload(event)">
            <div class="form-group">
                <label>Plik wideo (MP4, MOV)</label>
                <input type="file" id="film-video" accept="video/*" required>
            </div>
            <div class="form-group">
                <label>Miniaturka (JPG/PNG)</label>
                <input type="file" id="film-thumbnail" accept="image/jpeg,image/png,image/webp">
                <div id="film-thumb-preview" style="margin-top:8px"></div>
            </div>
            <div class="form-group">
                <label>Napisy SRT</label>
                <input type="file" id="film-subtitle" accept=".srt,.vtt">
            </div>
            <div class="form-group">
                <label>Tytu\u0142</label>
                <input type="text" id="film-title" maxlength="100" placeholder="Tytu\u0142 filmu">
            </div>
            <div class="form-row">
                <div class="form-group" style="flex:1">
                    <label>Opis Facebook <span style="color:var(--text-dim)">(d\u0142ugi)</span></label>
                    <textarea id="film-fb-desc" rows="8" placeholder="Rozbudowany opis na Facebooka..."></textarea>
                </div>
                <div class="form-group" style="flex:1">
                    <label>Opis YouTube <span style="color:var(--text-dim)">(z timeline)</span></label>
                    <textarea id="film-yt-desc" rows="8" placeholder="Opis z timeline na YouTube..."></textarea>
                </div>
            </div>
            <div class="form-row">
                <div class="form-group" style="flex:1">
                    <label>Konto Facebook <span style="color:var(--text-dim)">(opcjonalne)</span></label>
                    <select id="film-fb-account">
                        <option value="">-- z harmonogramu --</option>
                        ${fbOptions}
                    </select>
                </div>
                <div class="form-group" style="flex:1">
                    <label>Data publikacji FB <span style="color:var(--text-dim)">(opcjonalne)</span></label>
                    <input type="datetime-local" id="film-fb-date">
                </div>
            </div>
            <div class="form-row">
                <div class="form-group" style="flex:1">
                    <label>Konto YouTube <span style="color:var(--text-dim)">(opcjonalne)</span></label>
                    <select id="film-yt-account">
                        <option value="">-- z harmonogramu --</option>
                        ${ytOptions}
                    </select>
                </div>
                <div class="form-group" style="flex:1">
                    <label>Data publikacji YT <span style="color:var(--text-dim)">(opcjonalne)</span></label>
                    <input type="datetime-local" id="film-yt-date">
                </div>
            </div>
            <div class="form-row">
                <div class="form-group" style="flex:1">
                    <label>Tagi YT <span style="color:var(--text-dim)">(rozdzielone przecinkami)</span></label>
                    <input type="text" id="film-yt-tags" placeholder="tag1, tag2, tag3">
                </div>
                <div class="form-group" style="flex:0.5">
                    <label>Prywatno\u015b\u0107 YT</label>
                    <select id="film-yt-privacy">
                        <option value="public">Publiczny</option>
                        <option value="unlisted">Niepubliczny</option>
                        <option value="private">Prywatny</option>
                    </select>
                </div>
            </div>
            <div style="margin-top:16px">
                <button type="submit" class="btn btn-primary" id="film-submit-btn">Dodaj film</button>
            </div>
        </form>
    </div>`;

    // Thumbnail preview
    let _thumbPreviewUrl = null;
    document.getElementById('film-thumbnail').addEventListener('change', e => {
        if (_thumbPreviewUrl) {
            URL.revokeObjectURL(_thumbPreviewUrl);
            _thumbPreviewUrl = null;
        }
        const file = e.target.files[0];
        const preview = document.getElementById('film-thumb-preview');
        if (file) {
            _thumbPreviewUrl = URL.createObjectURL(file);
            preview.innerHTML = `<img src="${_thumbPreviewUrl}" style="max-width:200px;max-height:120px;border-radius:var(--radius)" alt="">`;
        } else {
            preview.innerHTML = '';
        }
    });
}

async function submitFilmUpload(e) {
    e.preventDefault();
    const btn = document.getElementById('film-submit-btn');
    btn.disabled = true;
    btn.textContent = 'Przesy\u0142anie...';

    try {
        const fd = new FormData();
        const videoFile = document.getElementById('film-video').files[0];
        if (!videoFile) { toast('Wybierz plik wideo', 'error'); return; }
        fd.append('video', videoFile);

        const thumbFile = document.getElementById('film-thumbnail').files[0];
        if (thumbFile) fd.append('thumbnail', thumbFile);

        const subFile = document.getElementById('film-subtitle').files[0];
        if (subFile) fd.append('subtitle', subFile);

        fd.append('title', document.getElementById('film-title').value || videoFile.name.replace(/\.[^.]+$/, ''));
        fd.append('fb_description', document.getElementById('film-fb-desc').value);
        fd.append('yt_description', document.getElementById('film-yt-desc').value);
        fd.append('yt_tags', document.getElementById('film-yt-tags').value);
        fd.append('yt_privacy', document.getElementById('film-yt-privacy').value);

        const fbAcc = document.getElementById('film-fb-account').value;
        const fbDate = document.getElementById('film-fb-date').value;
        if (fbAcc) fd.append('fb_account_id', fbAcc);
        if (fbDate) fd.append('fb_publish_date', fbDate);

        const ytAcc = document.getElementById('film-yt-account').value;
        const ytDate = document.getElementById('film-yt-date').value;
        if (ytAcc) fd.append('yt_account_id', ytAcc);
        if (ytDate) fd.append('yt_publish_date', ytDate);

        await api('POST', '/films/upload', fd, true);
        toast('Film dodany', 'success');
        filmsTab = 'list';
        await renderFilmsView();
    } catch (err) {
        toast('B\u0142\u0105d: ' + err.message, 'error');
    } finally {
        btn.disabled = false;
        btn.textContent = 'Dodaj film';
    }
}

async function renderFilmSchedule(container, fbAccounts, ytAccounts) {
    try {
        const [sched, fbScheds] = await Promise.all([
            api('GET', '/films/schedule'),
            api('GET', '/films/schedule/fb'),
        ]);
        const days = ['pon', 'wt', '\u015br', 'czw', 'pt', 'sob', 'nd'];
        const daysEn = ['mon', 'tue', 'wed', 'thu', 'fri', 'sat', 'sun'];

        function buildScheduleFields(prefix, dow, time, startDate, enabled) {
            const activeDays = dow === '*' ? daysEn : dow.split(',').map(d => d.trim());
            const [h, m] = (time || '12:00').split(':');
            return `
                <div class="schedule-row" style="margin-bottom:12px">
                    <div class="schedule-field">
                        <label>Aktywny</label>
                        <select id="fsched-${prefix}-enabled">
                            <option value="1" ${enabled ? 'selected' : ''}>Tak</option>
                            <option value="0" ${!enabled ? 'selected' : ''}>Nie</option>
                        </select>
                    </div>
                    <div class="schedule-field">
                        <label>Godzina</label>
                        <div class="time-slot">
                            <select id="fsched-${prefix}-hour">${buildHourOptions(h)}</select>
                            <span class="time-sep">:</span>
                            <select id="fsched-${prefix}-minute">${buildMinuteOptions(m)}</select>
                        </div>
                    </div>
                </div>
                <div class="schedule-row" style="margin-bottom:12px">
                    <div class="schedule-field">
                        <label>Dni tygodnia</label>
                        <div class="days-selector">
                            ${days.map((d, i) => `<button type="button" class="day-btn ${activeDays.includes(daysEn[i]) ? 'active' : ''}"
                                data-day="${daysEn[i]}" data-prefix="${prefix}" onclick="this.classList.toggle('active')">${d}</button>`).join('')}
                        </div>
                    </div>
                    <div class="schedule-field">
                        <label>Nie planuj przed</label>
                        <input type="date" id="fsched-${prefix}-start" value="${startDate || ''}" style="padding:6px 10px;border-radius:var(--radius);border:1px solid var(--border);background:var(--surface-2);color:var(--text)">
                    </div>
                </div>`;
        }

        const fbPanels = fbAccounts.map(acc => {
            const s = fbScheds.find(x => x.account_id === acc.id) || {};
            const prefix = `fb${acc.id}`;
            return `<div class="schedule-panel" style="margin-bottom:16px;padding:16px;background:var(--surface-2);border-radius:var(--radius)">
                <h4 style="margin:0 0 12px">${esc(acc.name)}</h4>
                ${buildScheduleFields(prefix, s.day_of_week || '*', s.publish_time || '12:00', s.start_date, s.enabled)}
            </div>`;
        }).join('');

        const ytAcc = ytAccounts[0];
        const ytPanel = `<div class="schedule-panel" style="margin-bottom:16px;padding:16px;background:var(--surface-2);border-radius:var(--radius)">
            <h4 style="margin:0 0 12px">${ytAcc ? esc(ytAcc.name) : '— brak konta YT —'}</h4>
            ${buildScheduleFields('yt', sched.yt_day_of_week || '*', sched.yt_publish_time || '18:00', sched.yt_start_date, sched.yt_enabled)}
        </div>`;

        container.innerHTML = `<div class="tab-content active">
            <h3 style="margin-bottom:12px">Facebook \u2014 harmonogram per konto</h3>
            ${fbPanels || '<p style="color:var(--text-dim)">Brak kont Facebook/Instagram.</p>'}
            <h3 style="margin:20px 0 12px">YouTube</h3>
            ${ytPanel}
            <div style="margin:12px 0 16px;color:var(--text-dim);font-size:13px">
                Film dostaje dat\u0119 automatycznie gdy ma: tytu\u0142, opis FB/YT, miniaturk\u0119 i plik SRT.
            </div>
            <button class="btn btn-primary" onclick="saveFilmSchedule()">Zapisz harmonogram film\u00f3w</button>
        </div>`;
    } catch (e) {
        container.innerHTML = `<div class="tab-content active"><p style="color:var(--red)">B\u0142\u0105d: ${esc(e.message)}</p></div>`;
    }
}

async function saveFilmSchedule() {
    function getFieldsForPrefix(prefix) {
        const enabled = document.getElementById(`fsched-${prefix}-enabled`)?.value === '1';
        const hour = document.getElementById(`fsched-${prefix}-hour`)?.value || '12';
        const minute = document.getElementById(`fsched-${prefix}-minute`)?.value || '00';
        const startDate = document.getElementById(`fsched-${prefix}-start`)?.value || null;
        const activeDays = Array.from(
            document.querySelectorAll(`.day-btn[data-prefix="${prefix}"].active`)
        ).map(b => b.dataset.day);
        return {
            enabled,
            publish_time: `${hour}:${minute}`,
            day_of_week: activeDays.length === 7 ? '*' : (activeDays.join(',') || '*'),
            start_date: startDate,
        };
    }
    try {
        const fbAccs = accounts.filter(a => a.type === 'instagram_facebook');
        const ytAccs = accounts.filter(a => a.type === 'youtube');
        const saves = fbAccs.map(acc => api('PUT', `/films/schedule/fb/${acc.id}`, getFieldsForPrefix(`fb${acc.id}`)));
        const ytData = getFieldsForPrefix('yt');
        saves.push(api('PUT', '/films/schedule', {
            yt_account_id: ytAccs[0] ? ytAccs[0].id : null,
            yt_enabled: ytData.enabled,
            yt_publish_time: ytData.publish_time,
            yt_day_of_week: ytData.day_of_week,
            yt_start_date: ytData.start_date,
        }));
        await Promise.all(saves);
        toast('Harmonogram film\u00f3w zapisany', 'success');
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

let _filmsFilterFbAccount = '';

async function renderFilmList(container) {
    const fbAccounts = accounts.filter(a => a.type === 'instagram_facebook');
    const url = _filmsFilterFbAccount ? `/films?fb_account_id=${_filmsFilterFbAccount}` : '/films';
    const films = await api('GET', url);
    _filmsData = films;
    _filmsShown = 0;

    const filterBar = `<div style="display:flex;gap:8px;align-items:center;margin-bottom:12px;flex-wrap:wrap">
        <label style="font-size:13px;color:var(--text-dim)">Konto FB:</label>
        <select onchange="_filmsFilterFbAccount=this.value;renderFilmsView()" style="padding:4px 8px;border-radius:var(--radius);border:1px solid var(--border);background:var(--surface-2);color:var(--text)">
            <option value="" ${!_filmsFilterFbAccount ? 'selected' : ''}>Wszystkie</option>
            ${fbAccounts.map(a => `<option value="${a.id}" ${_filmsFilterFbAccount == a.id ? 'selected' : ''}>${esc(a.name)}</option>`).join('')}
        </select>
        <span style="font-size:13px;color:var(--text-dim)">${films.length} film\u00f3w</span>
    </div>`;

    if (films.length === 0) {
        container.innerHTML = `<div class="tab-content active">
            ${filterBar}
            <div class="empty-state">
                <div class="empty-state-icon">\u{1F3AC}</div>
                <div class="empty-state-text">Brak film\u00f3w</div>
                <div class="empty-state-sub">Dodaj film w zak\u0142adce "Dodaj film"</div>
            </div>
        </div>`;
        return;
    }

    container.innerHTML = `<div class="tab-content active">
        ${filterBar}
        <div class="video-list" id="films-list"></div>
    </div>`;
    showMoreFilms();
}

function buildFilmCard(f) {
    const thumbUrl = f.thumbnail_filename
        ? filmFileUrl(f.id, f.thumbnail_filename)
        : (f.video_filename ? filmFileUrl(f.id, f.video_filename) + '#t=1' : '');
    const dur = f.duration ? fmtDuration(f.duration) : '';
    const size = f.file_size ? fmtSize(f.file_size) : '';

    function statusBadge(status) {
        const labels = { draft: 'Szkic', scheduled: 'Zaplanowany', publishing: 'Publikowanie...', published: 'Opublikowany', failed: 'B\u0142\u0105d' };
        return `<span class="status-badge ${status}">${labels[status] || status}</span>`;
    }

    const fbLine = f.fb_account_id
        ? `<div class="film-target"><span class="platform-badge fb">FB</span> ${esc(f.fb_account_name || '')} ${f.fb_publish_date ? '\u2022 ' + fmtDateFull(f.fb_publish_date) : ''} ${statusBadge(f.fb_status)}</div>`
        : '';
    const ytLine = f.yt_account_id
        ? `<div class="film-target"><span class="platform-badge yt">YT</span> ${esc(f.yt_account_name || '')} ${f.yt_publish_date ? '\u2022 ' + fmtDateFull(f.yt_publish_date) : ''} ${statusBadge(f.yt_status)}</div>`
        : '';

    const hasThumb = !!f.thumbnail_filename;
    const hasSrt = !!f.subtitle_filename;

    return `<div class="film-card">
        <div class="film-thumbnail">
            ${hasThumb
                ? `<img data-src="${esc(thumbUrl)}" alt="" class="lazy-thumb" style="width:100%;height:100%;object-fit:cover">`
                : `<video data-src="${esc(thumbUrl)}" preload="none" muted style="width:100%;height:100%;object-fit:cover"></video>`}
            ${dur ? `<span class="film-duration">${dur}</span>` : ''}
        </div>
        <div class="video-info" style="flex:1">
            <div class="video-title">${esc(f.title || f.original_filename || f.video_filename)}</div>
            <div class="video-meta" style="margin-top:4px">
                ${size ? `<span>${size}</span>` : ''}
                ${hasThumb ? '<span class="file-badge">Miniaturka</span>' : ''}
                ${hasSrt ? '<span class="file-badge">SRT</span>' : ''}
            </div>
            <div class="film-targets" style="margin-top:8px">
                ${fbLine || '<div class="film-target" style="color:var(--text-dim)">FB: nie przypisano</div>'}
                ${ytLine || '<div class="film-target" style="color:var(--text-dim)">YT: nie przypisano</div>'}
            </div>
            ${f.fb_status === 'failed' && f.fb_error ? `<div style="color:var(--red);font-size:11px;margin-top:4px">FB: ${esc(f.fb_error)}</div>` : ''}
            ${f.yt_status === 'failed' && f.yt_error ? `<div style="color:var(--red);font-size:11px;margin-top:4px">YT: ${esc(f.yt_error)}</div>` : ''}
        </div>
        <div class="video-actions" style="flex-direction:column;gap:4px">
            <button class="btn btn-sm" onclick="showEditFilmModal(${f.id})">Edytuj</button>
            ${f.fb_account_id && f.fb_status !== 'published' ? `<button class="btn btn-success btn-sm" onclick="publishFilmNow(${f.id},'fb')">Publikuj FB</button>` : ''}
            ${f.yt_account_id && f.yt_status !== 'published' ? `<button class="btn btn-success btn-sm" onclick="publishFilmNow(${f.id},'yt')">Publikuj YT</button>` : ''}
            <button class="btn btn-danger btn-sm" onclick="confirmDeleteFilm(${f.id})">Usu\u0144</button>
        </div>
    </div>`;
}

function showMoreFilms() {
    const list = document.getElementById('films-list');
    const end = Math.min(_filmsShown + PAGE_SIZE, _filmsData.length);
    let html = '';
    for (let i = _filmsShown; i < end; i++) {
        html += buildFilmCard(_filmsData[i]);
    }
    const oldBtn = document.getElementById('films-load-more');
    if (oldBtn) oldBtn.remove();
    list.insertAdjacentHTML('beforeend', html);
    _filmsShown = end;
    // Lazy load thumbnails
    list.querySelectorAll('img.lazy-thumb[data-src], video[data-src]').forEach(el => thumbObserver.observe(el));
    if (_filmsShown < _filmsData.length) {
        list.insertAdjacentHTML('beforeend',
            `<div id="films-load-more" class="load-more-bar">
                <button class="btn" onclick="showMoreFilms()">Poka\u017c wi\u0119cej (${_filmsData.length - _filmsShown})</button>
            </div>`);
    }
}

function fmtDuration(seconds) {
    const h = Math.floor(seconds / 3600);
    const m = Math.floor((seconds % 3600) / 60);
    const s = Math.floor(seconds % 60);
    if (h > 0) return `${h}:${String(m).padStart(2,'0')}:${String(s).padStart(2,'0')}`;
    return `${m}:${String(s).padStart(2,'0')}`;
}

async function publishFilmNow(filmId, platform) {
    if (!confirm(`Opublikowa\u0107 teraz na ${platform === 'fb' ? 'Facebooku' : 'YouTube'}?`)) return;
    try {
        await api('POST', `/films/${filmId}/publish/${platform}`);
        toast('Film zakolejkowany do publikacji', 'success');
        await renderFilmsView();
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

async function autoLinkReelsForFilm(filmId) {
    const resultEl = document.getElementById('ef-link-result');
    const prefixes = document.getElementById('ef-topic-prefixes')?.value || '';
    if (!prefixes.trim()) {
        if (resultEl) resultEl.textContent = 'Najpierw wpisz prefiksy nazw plik\u00f3w.';
        return;
    }
    try {
        // Persist prefixes first so the API sees them
        await api('PUT', `/films/${filmId}`, { topic_prefixes: prefixes });
        const res = await api('POST', `/films/${filmId}/auto-link-reels`);
        if (resultEl) resultEl.textContent = `Powi\u0105zano ${res.linked} rolek z kolejki.`;
        toast(`Powi\u0105zano ${res.linked} rolek`, 'success');
    } catch (e) {
        if (resultEl) resultEl.textContent = 'B\u0142\u0105d: ' + e.message;
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

async function generateFilmCommentsForFilm(filmId, regenerate) {
    const resultEl = document.getElementById('ef-link-result');
    if (resultEl) resultEl.textContent = 'Generowanie komentarzy AI w toku\u2026 (mo\u017ce potrwa\u0107)';
    // Persist current prefixes + template before generating
    try {
        const tpl = document.getElementById('ef-fb-comment-template')?.value || '';
        const pf = document.getElementById('ef-topic-prefixes')?.value || '';
        await api('PUT', `/films/${filmId}`, { topic_prefixes: pf, fb_comment_template: tpl });
        const res = await api('POST', `/films/${filmId}/generate-comments?regenerate=${regenerate ? 'true' : 'false'}`);
        if (resultEl) {
            resultEl.textContent = `Wygenerowano: ${res.generated}, pomini\u0119to (ju\u017c by\u0142y): ${res.skipped}, b\u0142\u0119d\u00f3w: ${res.failed.length}. Powi\u0105zanych rolek: ${res.total_linked}.`;
        }
        toast(`Wygenerowano ${res.generated} komentarzy`, 'success');
    } catch (e) {
        if (resultEl) resultEl.textContent = 'B\u0142\u0105d: ' + e.message;
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

async function confirmDeleteFilm(filmId) {
    if (!confirm('Na pewno usun\u0105\u0107 ten film?')) return;
    try {
        await api('DELETE', `/films/${filmId}`);
        toast('Film usuni\u0119ty', 'success');
        await renderFilmsView();
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}

async function showEditFilmModal(filmId) {
    const film = await api('GET', `/films/${filmId}`);
    const igFbAccounts = accounts.filter(a => a.type === 'instagram_facebook');
    const ytAccounts = accounts.filter(a => a.type === 'youtube');
    const fbOptions = igFbAccounts.map(a =>
        `<option value="${a.id}" ${a.id === film.fb_account_id ? 'selected' : ''}>${esc(a.name)}</option>`
    ).join('');
    const ytOptions = ytAccounts.map(a =>
        `<option value="${a.id}" ${a.id === film.yt_account_id ? 'selected' : ''}>${esc(a.name)}</option>`
    ).join('');

    const tags = (() => { try { return JSON.parse(film.yt_tags || '[]').join(', '); } catch { return ''; } })();

    let body = `
        <div class="form-group">
            <label>Tytu\u0142</label>
            <input type="text" id="ef-title" value="${esc(film.title || '')}" maxlength="100">
        </div>
        <div class="form-group">
            <label>Opis Facebook</label>
            <textarea id="ef-fb-desc" rows="6">${esc(film.fb_description || '')}</textarea>
        </div>
        <div class="form-group">
            <label>Opis YouTube</label>
            <textarea id="ef-yt-desc" rows="6">${esc(film.yt_description || '')}</textarea>
        </div>
        <div class="form-row">
            <div class="form-group" style="flex:1">
                <label>Konto Facebook</label>
                <select id="ef-fb-account">
                    <option value="">-- brak --</option>
                    ${fbOptions}
                </select>
            </div>
            <div class="form-group" style="flex:1">
                <label>Data publikacji FB</label>
                <input type="datetime-local" id="ef-fb-date" value="${film.fb_publish_date ? esc(film.fb_publish_date.substring(0, 16).replace(' ', 'T')) : ''}">
            </div>
        </div>
        <div class="form-row">
            <div class="form-group" style="flex:1">
                <label>Konto YouTube</label>
                <select id="ef-yt-account">
                    <option value="">-- brak --</option>
                    ${ytOptions}
                </select>
            </div>
            <div class="form-group" style="flex:1">
                <label>Data publikacji YT</label>
                <input type="datetime-local" id="ef-yt-date" value="${film.yt_publish_date ? esc(film.yt_publish_date.substring(0, 16).replace(' ', 'T')) : ''}">
            </div>
        </div>
        <div class="form-row">
            <div class="form-group" style="flex:1">
                <label>Tagi YT</label>
                <input type="text" id="ef-yt-tags" value="${esc(tags)}">
            </div>
            <div class="form-group" style="flex:0.5">
                <label>Prywatno\u015b\u0107 YT</label>
                <select id="ef-yt-privacy">
                    <option value="public" ${film.yt_privacy === 'public' ? 'selected' : ''}>Publiczny</option>
                    <option value="unlisted" ${film.yt_privacy === 'unlisted' ? 'selected' : ''}>Niepubliczny</option>
                    <option value="private" ${film.yt_privacy === 'private' ? 'selected' : ''}>Prywatny</option>
                </select>
            </div>
        </div>
        <hr style="margin:16px 0;border-color:var(--border)">
        <div class="form-group">
            <label>\u{1F3AC} Powi\u0105zane rolki — prefiksy nazw plik\u00f3w</label>
            <input type="text" id="ef-topic-prefixes" value="${esc(film.topic_prefixes || '')}"
                   placeholder="np. prl, polskaludowa, czyn">
            <div style="font-size:11px;color:var(--text-dim);margin-top:4px">
                Rozdzielone przecinkami. Rolki, kt\u00f3rych nazwa zaczyna si\u0119 od dowolnego z tych prefiks\u00f3w (np. <code>prl_bony.mp4</code>) zostan\u0105 powi\u0105zane z tym filmem. Po publikacji rolki na FB pojawi si\u0119 komentarz z linkiem do tego filmu.
            </div>
        </div>
        <div class="form-group">
            <label>Wskaz\u00f3wki dla AI (opcjonalnie)</label>
            <textarea id="ef-fb-comment-template" rows="2" placeholder="np. Pisz lekko, bez ostatecznych ocen. Podkre\u015bl, \u017ce film daje szerszy kontekst.">${esc(film.fb_comment_template || '')}</textarea>
        </div>
        <div class="form-group">
            <button class="btn btn-sm" type="button" onclick="autoLinkReelsForFilm(${film.id})">\u{1F517} Powi\u0105\u017c kolejk\u0119 z tym filmem</button>
            <button class="btn btn-sm" type="button" onclick="generateFilmCommentsForFilm(${film.id}, false)" ${film.fb_permalink ? '' : 'disabled title="Najpierw opublikuj film na FB lub ustaw fb_permalink"'}>\u2728 Wygeneruj komentarze AI (puste)</button>
            <button class="btn btn-sm" type="button" onclick="generateFilmCommentsForFilm(${film.id}, true)" ${film.fb_permalink ? '' : 'disabled'}>\u{1F501} Regeneruj wszystkie</button>
            <div id="ef-link-result" style="font-size:12px;color:var(--text-dim);margin-top:6px"></div>
        </div>

        <div class="form-group" style="margin-top:12px">
            <label>Podmie\u0144 pliki</label>
            <div class="form-row">
                <div style="flex:1"><label style="font-size:12px">Miniaturka</label><input type="file" id="ef-thumbnail" accept="image/*"></div>
                <div style="flex:1"><label style="font-size:12px">Napisy SRT</label><input type="file" id="ef-subtitle" accept=".srt,.vtt"></div>
            </div>
            <div style="font-size:11px;color:var(--text-dim);margin-top:4px">
                ${film.thumbnail_filename ? 'Miniaturka: ' + esc(film.thumbnail_filename) : 'Brak miniaturki'}
                \u2022 ${film.subtitle_filename ? 'Napisy: ' + esc(film.subtitle_filename) : 'Brak napis\u00f3w'}
            </div>
        </div>`;

    showModal('Edytuj film', body,
        `<button class="btn" onclick="closeModal()">Anuluj</button>
         <button class="btn btn-primary" onclick="saveFilmEdit(${filmId})">Zapisz</button>`);
}

async function saveFilmEdit(filmId) {
    const data = {
        title: document.getElementById('ef-title').value,
        fb_description: document.getElementById('ef-fb-desc').value,
        yt_description: document.getElementById('ef-yt-desc').value,
        fb_account_id: parseInt(document.getElementById('ef-fb-account').value) || null,
        fb_publish_date: document.getElementById('ef-fb-date').value || null,
        yt_account_id: parseInt(document.getElementById('ef-yt-account').value) || null,
        yt_publish_date: document.getElementById('ef-yt-date').value || null,
        yt_tags: document.getElementById('ef-yt-tags').value.split(',').map(t => t.trim()).filter(Boolean),
        yt_privacy: document.getElementById('ef-yt-privacy').value,
        topic_prefixes: document.getElementById('ef-topic-prefixes')?.value || '',
        fb_comment_template: document.getElementById('ef-fb-comment-template')?.value || '',
    };

    try {
        await api('PUT', `/films/${filmId}`, data);

        // Upload files if changed
        const thumbFile = document.getElementById('ef-thumbnail').files[0];
        const subFile = document.getElementById('ef-subtitle').files[0];
        if (thumbFile || subFile) {
            const fd = new FormData();
            if (thumbFile) fd.append('thumbnail', thumbFile);
            if (subFile) fd.append('subtitle', subFile);
            await api('POST', `/films/${filmId}/upload-file`, fd, true);
        }

        closeModal();
        toast('Film zaktualizowany', 'success');
        await renderFilmsView();
    } catch (e) {
        toast('B\u0142\u0105d: ' + e.message, 'error');
    }
}
