"""Read rendered comment blocks, never infer a comment from page-level prose."""
from __future__ import annotations

import json

# Evaluated by the project's isolated-world CDP reader. The only interactions
# permitted on a task-owned tab are scrolling and expanding a comment list.
# On an existing tab both are disabled. No access to cookies or page scripts.
_READ = r"""
({platform, discover, advance, first, limit, hosts, expected, include_author, include_comments}) => {
  const url = location.href;
  const out = {url, title: '', items: [], links: [], post_author: null, ready: document.readyState !== 'loading'};
  if (location.protocol === 'chrome-error:' || document.querySelector('#main-frame-error,.error-code')) {
    out.net_error = (document.querySelector('.error-code')?.innerText || 'ERR_CONNECTION_FAILED').trim().slice(0, 64);
    return out;
  }
  if (location.protocol !== 'https:' || !hosts.includes(location.hostname)) return out;
  // Before any scroll or expansion, ensure the tab is still showing this work.
  if (advance && expected) {
    const wanted = new URL(expected);
    const path = u => {
      const p = u.pathname.replace(/\/+$/, '');
      return platform === 'tiktok' && p === '/search/video' ? '/search' : p;
    };
    const here = new URL(url);
    const changed = key => wanted.searchParams.getAll(key).join('\0') !== here.searchParams.getAll(key).join('\0');
    if (path(wanted) !== path(here) || ['v', 'modal_id'].some(changed) ||
        ['q', 'keywords', 'search_query'].some(key => wanted.searchParams.has(key) && changed(key))) {
      advance = false;
    }
  }
  const visible = e => e && e.getClientRects().length && getComputedStyle(e).visibility === 'visible' &&
    !e.closest('[hidden],[aria-hidden="true"]');
  if (/^\/(?:checkpoint|challenge|captcha|verify)(?:\/|$)/i.test(location.pathname)
      || [...document.querySelectorAll('iframe[src*="captcha" i],#captcha-verify-container,[data-e2e="captcha"],#tiktok-verify-ele,.captcha_verify_container,.secsdk-captcha-wrapper')].some(visible)) {
    out.blocked = true;
    out.captcha_required = true;
    return out;
  }
  if (/^\/(?:login|uas\/login|authwall|accounts\/login|signin|signup|i\/flow\/login|login\.php)(?:\/|$)/i.test(location.pathname)) {
    out.blocked = true;
    out.login_required = true;
    return out;
  }
  // Never advance a partially parsed document. An explicitly selected tab
  // remains a single read of what is already visible.
  if (advance && !out.ready) return out;
  const txt = e => (e?.innerText || e?.textContent || '').trim();
  const href = e => e?.href || '';
  const pick = (root, selector) => [...root.querySelectorAll(selector)].find(visible);
  const loginWall = () => out.ready &&
    pick(document, '#login-modal,[data-e2e="login-modal"],.authwall-join-form,form.login__form,form#loginForm,#login-pannel');
  const commentList = ':is([data-e2e="comment-list"],[class*="DivCommentListContainer"],.comments-comments-list,ytd-comments)';
  // Scope loading indicators to the list we are reading. Video buffering
  // and unrelated background requests must not hold a completed list open.
  if (discover || include_comments) {
    const list = discover
      ? ':is([data-e2e="search-results"],[data-e2e="search-video-list"],.search-results-container,ytd-search,[data-e2e="user-post-item-list"])'
      : commentList;
    const spinner = discover
      ? '[data-e2e="search-loading"],[data-e2e="search-results-loading"]'
      : '[data-e2e="comment-loading"],[data-e2e="comment-list-loading"]';
    out.busy = !!pick(document, spinner + ',' + list + '[aria-busy="true"],' +
      list + ' :is([role="progressbar"],[aria-busy="true"],[data-e2e="loading"])');
    out.empty = !out.busy && !!pick(document, discover
      ? '[data-e2e="search-empty"],[data-e2e="search-no-result"],.search-reusables__no-results-container'
      : '[data-e2e="comment-empty"],[data-e2e="comment-list-empty"],[data-e2e="comments-disabled"]');
  }
  const scroll = el => {
    if (!advance) return;
    // On short-video posts the outer scroller navigates to another video.
    // Never bubble a comment scroll into that scroller, even on an empty list.
    const restricted = !discover && ['tiktok', 'douyin'].includes(platform);
    const boundary = restricted && el?.closest(commentList);
    if (restricted && !boundary) return;
    let area = el;
    while (area && area !== document.body) {
      if (area.scrollHeight > area.clientHeight + 8 && /auto|scroll/.test(getComputedStyle(area).overflowY)) {
        area.scrollBy(0, Math.max(300, area.clientHeight * 0.85));
        return;
      }
      if (area === boundary) return;
      area = area.parentElement;
    }
    if (!restricted) window.scrollBy(0, Math.max(400, innerHeight * 0.85));
  };
  out.title = (document.querySelector('meta[property="og:title"]')?.content || document.title).slice(0, 320);
  const summary = pick(document, {
    linkedin:'.feed-shared-update-v2__description,.update-components-update-v2__commentary',
    douyin:'[data-e2e="video-desc"],[data-e2e="detail-video-info"] h1',
    tiktok:'[data-e2e="browse-video-desc"],[data-e2e="video-desc"]',
    instagram:'article h1',
    youtube:'ytd-watch-metadata h1'
  }[platform]);
  out.context = (txt(summary) || document.querySelector('meta[property="og:description"]')?.content || out.title).slice(0, 320);
  if (discover) {
    const selectors = {
      linkedin:'a[href*="/posts/"],a[href*="/feed/update/"],a[href*="/pulse/"]',
      douyin:'a[href*="/video/"],a[href*="/note/"],a[href*="modal_id="]',
      tiktok:'a[href*="/video/"],a[href*="/photo/"]',
      instagram:'a[href*="/p/"],a[href*="/reel/"]',
      youtube:'a[href*="/watch?"],a[href*="/shorts/"],a[href*="/post/"]'
    };
    const seen = new Set();
    const add = (url, title) => {
      if (!url || seen.has(url) || seen.size >= 200) return;
      seen.add(url);
      out.links.push({url, title: title.slice(0, 100)});
    };
    for (const el of document.querySelectorAll(selectors[platform])) {
      if (visible(el)) add(href(el), txt(el) || el.getAttribute('aria-label') || el.title || '');
    }
    if (platform === 'linkedin') {
      for (const block of document.querySelectorAll('[data-urn*="urn:li:activity:"],[data-id*="urn:li:activity:"]')) {
        const urn = (block.dataset.urn || block.dataset.id || '').match(/^urn:li:activity:\d+$/);
        if (urn && visible(block)) add('https://www.linkedin.com/feed/update/' + urn[0] + '/', txt(block));
      }
    }
    if (!out.links.length && loginWall()) {
      out.blocked = true;
      out.login_required = true;
      return out;
    }
    if (!out.busy && !out.empty && out.links.length < limit) scroll(document.querySelector(selectors[platform]));
    return out;
  }
  if (include_author) {
    const authorDefs = {
      linkedin: [
        '.update-components-actor a[href*="/in/"],.update-components-actor a[href*="/company/"],.feed-shared-actor a[href*="/in/"],.feed-shared-actor a[href*="/company/"]',
        '.update-components-actor__name,.feed-shared-actor__name,.update-components-actor__title',
        '.update-components-actor__description,.feed-shared-actor__description',
        '.feed-shared-update-v2__description,.update-components-update-v2__commentary'
      ],
      douyin: [
        '[data-e2e="detail-video-info"] a[href*="/user/"],[data-e2e="video-author"] a[href*="/user/"],.author-info a[href*="/user/"]',
        '[data-e2e="user-info-nickname"],[data-e2e="video-author-name"],[data-e2e="detail-video-info"] a[href*="/user/"]',
        '[data-e2e="user-info-desc"]',
        '[data-e2e="video-desc"],[data-e2e="detail-video-info"] h1'
      ],
      tiktok: [
        '[data-e2e="browse-username"] a[href*="/@"],[data-e2e="video-author-uniqueid"] a[href*="/@"],a[data-e2e="video-author-avatar"]',
        '[data-e2e="browse-username"],[data-e2e="video-author-nickname"],[data-e2e="video-author-uniqueid"]',
        '',
        '[data-e2e="browse-video-desc"],[data-e2e="video-desc"]'
      ],
      instagram: [
        'article header a[href^="/"]:not([href*="/p/"]):not([href*="/reel/"])',
        'article header a[href^="/"]:not([href*="/p/"]):not([href*="/reel/"])',
        '',
        'article h1,article ul li:first-child span[dir="auto"]'
      ],
      youtube: [
        'ytd-video-owner-renderer a[href^="/@"],ytd-video-owner-renderer a[href^="/channel/"],#owner #channel-name a',
        '#owner #channel-name a,#owner #channel-name',
        '',
        'ytd-watch-metadata h1,#description-inline-expander'
      ]
    };
    const [aLinkSel, aNameSel, aBioSel, aBodySel] = authorDefs[platform] || [];
    const pickOut = sel => sel ? [...document.querySelectorAll(sel)].find(n =>
      visible(n) && !n.closest('[data-e2e="comment-item"],[data-e2e="comment-reply-item"],.comments-comment-item,.comments-comment-entity,ytd-comment-renderer,ytd-comment-view-model')
    ) : null;
    const aLink = pickOut(aLinkSel);
    const aNameEl = pickOut(aNameSel);
    const aBioEl = pickOut(aBioSel);
    const aBodyEl = pickOut(aBodySel);
    let aName = (txt(aNameEl) || txt(aLink) || '').split('\n')[0].trim();
    let aUrl = href(aLink);
    if (!aName && platform === 'tiktok' && aBodyEl) {
      const m = location.pathname.match(/^\/(@[^/]+)\/(?:video|photo)\//);
      if (m) {
        aName = m[1];
        aUrl = location.origin + '/' + m[1];
      }
    }
    const postText = (txt(aBodyEl) || '').trim();
    const bio = txt(aBioEl).slice(0, 200);
    const fullText = (bio ? `${bio} | ${postText}` : postText).slice(0, 8000);
    if (aName && fullText) {
      const timeEl = pickOut('article time,time');
      out.post_author = {
        author: aName.slice(0, 120),
        profile_url: aUrl,
        text: fullText,
        posted_at: timeEl?.getAttribute('datetime') || txt(timeEl),
      };
    }
  }
  if (!include_comments) {
    if (!out.post_author && loginWall()) out.login_required = true;
    return out;
  }
  const definitions = {
    linkedin: [
      '.comments-comment-entity,.comments-comment-item,[data-urn^="urn:li:comment:"]',
      'a[href*="/in/"],a[href*="/company/"]',
      '.comments-comment-item__main-content,.comments-comment-entity__main-content,.comments-comment-item-content-body,.comments-comment-entity__comment-text,.update-components-text,[data-test-id="comment-text"]',
      '.comments-post-meta__name-text,.comments-comment-meta__description-title,.comments-comment-meta__description-title-text',
      'a[href*="commentUrn="],a[href*="commentId="]'
    ],
    douyin: [
      '[data-e2e="comment-item"],[data-e2e="comment-reply-item"]',
      'a[href*="/user/"]',
      '[data-e2e="comment-content"],[data-e2e="comment-item-text"],[data-e2e="comment-item-content"],[data-e2e="comment-text"],[class*="comment-content"],[class*="commentContent"]',
      '[data-e2e="comment-user-name"],[data-e2e="comment-author"]',
      'a[href*="comment_id="]'
    ],
    tiktok: [
      '[class*="DivCommentContentContainer"],[class*="DivCommentContentWrapper"],[data-e2e="comment-item"],[class*="DivCommentObjectWrapper"]',
      'a[href*="/@"]',
      '[data-e2e="comment-level-1"],[data-e2e="comment-level-2"],[data-e2e="comment-content"]',
      '[data-e2e="comment-username-1"],[data-e2e="comment-username-2"]',
      'a[href*="comment_id="]'
    ],
    instagram: [
      'article ul li,div[role="dialog"] ul li',
      'a[href^="/"]:not([href*="/p/"]):not([href*="/reel/"])',
      'span[dir="auto"]:not(a *):not(button *):not(h3 *):not(h2 *)',
      'h3,h4',
      'a[href*="/c/"]'
    ],
    youtube: [
      'ytd-comment-view-model,ytd-comment-renderer,yt-comment-view-model,ytd-comment-thread-renderer',
      'a#author-text,a[href^="/@"],a[href^="/channel/"]',
      '#content-text',
      '#author-text',
      '#published-time-text a,a#published-time-text,a[href*="lc="]'
    ]
  };
  const [root, author, content, name, link] = definitions[platform];
  const selector = root + ',[data-comment-id]';
  let anchor;
  for (const block of document.querySelectorAll(selector)) {
    if (out.items.length >= limit || !visible(block)) continue;
    // Own fields only: a nested reply cannot supply its parent's body or author.
    const inside = sel => [...block.querySelectorAll(sel)].find(n =>
      visible(n) && n.closest(selector) === block && !n.querySelector(selector));
    const user = inside('a[data-comment-author]') || inside(author);
    const label = inside('[data-comment-author]') || inside(name);
    let body = inside('[data-comment-text]') || inside(content);
    if (!body && platform === 'douyin' && user) {
      // Some Douyin layouts expose a content span with an emoji-text marker only.
      body = [...block.querySelectorAll('span[data-e2e="comment-content-text"],span[data-emoji-text]')]
        .find(n => visible(n) && !n.closest('a,button') && n.closest(selector) === block);
    }
    const by = (txt(label) || txt(user) || user?.getAttribute('aria-label') || user?.title ||
      (user && [...block.querySelectorAll(author)].find(n => visible(n) && href(n) === href(user)
        && n.closest(selector) === block && txt(n))?.innerText) || '').trim().split('\n')[0];
    const text = txt(body);
    const permalink = href(inside(link));
    if (!by || !text || body?.contains(user) || user?.contains(body)) continue;
    if (platform === 'instagram' && !permalink && !inside('button')) continue;
    const time = inside('time');
    let cid = block.dataset.commentId || block.dataset.urn || '';
    if (!cid && permalink) {
      try {
        const sp = new URL(permalink).searchParams;
        cid = ['commentUrn','commentId','comment_id','lc'].map(k => sp.get(k)).find(Boolean) || '';
      } catch {}
    }
    out.items.push({
      author: by.slice(0, 120), text: text.slice(0, 8000), profile_url: href(user),
      posted_at: time?.getAttribute('datetime') || txt(time),
      comment_id: cid, comment_url: permalink
    });
    anchor = block;
  }
  if (!anchor && loginWall()) {
    out.comments_login_required = true;
    return out;
  }
  if (advance && out.ready && !out.busy && !out.empty && out.items.length < limit) {
    const drawer = pick(document, commentList);
    const toggle = first && !anchor && !drawer && pick(document, {
      linkedin:'button.comment-button,button[data-control-name="comment"]',
      douyin:'[data-e2e="feed-comment-icon"],[data-e2e="comment-icon"]',
      tiktok:'[data-e2e="comment-icon"]',
      youtube:'ytd-reel-video-renderer[is-active] #comments-button button',
      instagram:'button[aria-label="View comments"]'
    }[platform]);
    const more = pick(document, '.comments-comments-list__load-more-comments-button,.comments-comments-list__load-more-comments-button--cr,[data-e2e="view-more-1"]');
    if (toggle && !toggle.closest('form,a') && !toggle.matches(':disabled,[aria-disabled="true"],[aria-expanded="true"]')) {
      toggle.click();
      out.opened = true;
    } else if (more && !more.closest('form,a')) more.click();
    else scroll(anchor || drawer);
  }
  return out;
}
"""


def expression(*, channel, discover, advance, first, limit, expected="", include_author=True, include_comments=True):
    from .comment_data import HOSTS

    options = {
        "platform": channel, "discover": discover, "advance": advance,
        "first": first, "limit": limit, "hosts": HOSTS[channel], "expected": expected,
        "include_author": bool(include_author), "include_comments": bool(include_comments),
    }
    return "(" + _READ + ")(" + json.dumps(options) + ")"
