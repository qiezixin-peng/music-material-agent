from __future__ import annotations

_STATE_INSPECT_JS = """
(() => {
  const titleEl = document.querySelector('h1.title, .track-title');
  const title = titleEl ? (titleEl.textContent || '').trim() : '';
  const bodyText = document.body ? (document.body.innerText || '') : '';
  const coverEl = document.querySelector('.cover-player img, .track-cover-entry img');
  const coverLoaded = Boolean(coverEl && coverEl.complete && coverEl.naturalWidth > 0);
  const hasCaptcha = /安全验证|验证码|滑块验证|请完成验证/.test(bodyText);
  return {
    title,
    docTitle: document.title || '',
    coverLoaded,
    hasCaptcha,
  };
})()
"""


def _build_frame_js() -> str:
    return r"""
(() => {
  const prevFrameStyle = document.getElementById('mma-soda-frame-style');
  if (prevFrameStyle) prevFrameStyle.remove();

  for (const sel of ['.rs-layout__header', '.top-banner-br', '.track-enter-area', '.pc-download-btn']) {
    for (const el of document.querySelectorAll(sel)) {
      el.style.display = 'none';
    }
  }

  const ignoreRe = /(?:滚动歌词|翻译贡献者|歌词贡献者)/i;
  const creditRe = /(?:作词|作曲|编曲|制作人?|出品人?|出品方|出品|发行|监制|混音师?|混音|录音师?|录音|母带|企划|策划|统筹|推广|和声|唱片公司|版权|著作权|未经.*许可|(?:^|[\s\/\\])(?:词|曲)(?=[\s:：\/\\]|Lyrics|Composed)[^:：\n]{0,20}[:：]|(?:^|[\s\/\\])(?:OP|SP)\s*[:：]|\b(?:Lyricist|Composer|Arranger|Producer|Publisher)\b|\b(?:Lyrics|Composed|Produced)\s*[:：])/i;
  const copyrightRe = /(?:©|℗|版权|著作权|未经.*许可|唱片公司|出品方|出品人|发行公司|发行方|(?:^|[\s\/\\])(?:OP|SP)\s*[:：]|\bPublisher\b)/i;

  const wrapper = document.querySelector('.lyrics-viewer-wrapper');
  const viewer = document.querySelector('.lyrics-viewer');
  const lineNodes = Array.from(document.querySelectorAll('.track-lyrics-content .lyric-sentence'));
  const sampleLyric = lineNodes[0] || document.querySelector('.lyric-sentence');
  const baseFontFamily = sampleLyric
    ? getComputedStyle(sampleLyric).fontFamily
    : getComputedStyle(document.body).fontFamily;

  const ssrNodes = Array.from(document.querySelectorAll('.track-lyric-entry .ssr-lyric'));
  const ssrTexts = ssrNodes.map(n => (n.textContent || '').trim());

  let lastHeadCreditIdx = -1;
  let nonCreditStreak = 0;
  const headLimit = Math.min(ssrTexts.length, 16);
  for (let i = 0; i < headLimit; i++) {
    const txt = ssrTexts[i];
    if (!txt) continue;
    if (ignoreRe.test(txt)) {
      if (lastHeadCreditIdx >= 0) break;
      continue;
    }
    if (creditRe.test(txt) || copyrightRe.test(txt)) {
      lastHeadCreditIdx = i;
      nonCreditStreak = 0;
    } else if (lastHeadCreditIdx >= 0) {
      nonCreditStreak += 1;
      if (nonCreditStreak >= 3) break;
    }
  }

  const tailCopyrightIndices = [];
  const tailStart = Math.max(lastHeadCreditIdx + 1, ssrTexts.length - 8);
  for (let i = tailStart; i < ssrTexts.length; i++) {
    const txt = ssrTexts[i];
    if (!txt || ignoreRe.test(txt)) continue;
    if (copyrightRe.test(txt)) {
      tailCopyrightIndices.push(i);
      if (tailCopyrightIndices.length >= 4) break;
    }
  }

  const normLine = s => (s || '').replace(/\s+/g, ' ').trim();
  const activeLineSet = new Set(
    lineNodes
      .filter(n => getComputedStyle(n).display !== 'none')
      .map(n => normLine(n.textContent))
      .filter(Boolean)
  );
  let headCreditsMissingFromActive = false;
  if (lastHeadCreditIdx >= 0) {
    for (let i = 0; i <= lastHeadCreditIdx; i++) {
      const txt = ssrTexts[i];
      if (txt && !ignoreRe.test(txt) && (creditRe.test(txt) || copyrightRe.test(txt))) {
        if (!activeLineSet.has(normLine(txt))) {
          headCreditsMissingFromActive = true;
          break;
        }
      }
    }
  }

  const needsExpanded = (lastHeadCreditIdx >= 2) || (tailCopyrightIndices.length > 0) || headCreditsMissingFromActive;
  let visibleLyrics = [];

  if (needsExpanded) {
    const selectedSet = new Set();
    if (lastHeadCreditIdx >= 0) {
      const capEnd = Math.min(lastHeadCreditIdx, 11);
      for (let i = 0; i <= capEnd; i++) {
        if (ssrTexts[i]) selectedSet.add(i);
      }
    } else {
      for (let i = 0; i < Math.min(2, ssrNodes.length); i++) {
        if (ssrTexts[i]) selectedSet.add(i);
      }
    }
    for (const idx of tailCopyrightIndices) {
      selectedSet.add(idx);
    }

    if (wrapper) {
      wrapper.style.display = 'none';
      if (wrapper.parentElement && !wrapper.parentElement.classList.contains('track-lyric-entry')) {
        wrapper.parentElement.style.display = 'none';
      }
    }

    const count = selectedSet.size;
    let coverSize = 230;
    let fontSize = 15;
    let lineHeight = 20;
    let gap = 3;
    let bodyTopPad = '24px';
    let lyricPad = '14px 24px 8px';
    if (count <= 2) {
      coverSize = 380;
      fontSize = 18;
      lineHeight = 26;
      gap = 6;
      bodyTopPad = '52px';
      lyricPad = '18px 24px 12px';
    } else if (count <= 5) {
      coverSize = 310;
      fontSize = 18;
      lineHeight = 25;
      gap = 5;
      bodyTopPad = '52px';
    } else if (count <= 8) {
      coverSize = 265;
      fontSize = 16;
      lineHeight = 22;
      gap = 4;
      bodyTopPad = '36px';
    }

    const styleEl = document.createElement('style');
    styleEl.id = 'mma-soda-frame-style';
    styleEl.textContent =
      '.rs-layout--full-height,' +
      '.rs-layout--full-height > .rs-layout__body,' +
      '.track-responsive-shell {' +
      '  height: auto !important;' +
      '  min-height: 0 !important;' +
      '  overflow: visible !important;' +
      '  --track-cover-size: ' + coverSize + 'px !important;' +
      '  --track-shell-top-space: ' + bodyTopPad + ' !important;' +
      '}' +
      '.rs-layout__body {' +
      '  padding-top: ' + bodyTopPad + ' !important;' +
      '}' +
      '.track-media-grid {' +
      '  height: auto !important;' +
      '  flex: 0 0 auto !important;' +
      '  overflow: visible !important;' +
      '  grid-template-rows: 16px ' + coverSize + 'px auto !important;' +
      '}' +
      '.track-cover-entry {' +
      '  --track-cover-size: ' + coverSize + 'px !important;' +
      '  height: ' + coverSize + 'px !important;' +
      '  overflow: visible !important;' +
      '}' +
      '.track-lyric-entry {' +
      '  display: flex !important;' +
      '  flex-direction: column !important;' +
      '  align-items: center !important;' +
      '  justify-content: center !important;' +
      '  gap: ' + gap + 'px !important;' +
      '  height: auto !important;' +
      '  max-height: none !important;' +
      '  overflow: visible !important;' +
      '  padding: ' + lyricPad + ' !important;' +
      '}';
    document.head.appendChild(styleEl);
    for (const el of document.querySelectorAll('.track-cover-entry')) {
      el.style.setProperty('--track-cover-size', coverSize + 'px', 'important');
    }

    let firstVisible = true;
    ssrNodes.forEach((node, idx) => {
      if (!selectedSet.has(idx)) {
        node.style.display = 'none';
        return;
      }
      const text = ssrTexts[idx];
      if (!text) {
        node.style.display = 'none';
        return;
      }
      node.style.display = 'block';
      node.style.width = '100%';
      node.style.maxWidth = '740px';
      node.style.textAlign = 'center';
      node.style.whiteSpace = 'normal';
      node.style.wordBreak = 'break-word';
      node.style.fontFamily = baseFontFamily;
      node.style.fontSize = fontSize + 'px';
      node.style.lineHeight = lineHeight + 'px';
      node.style.fontWeight = firstVisible ? '600' : '500';
      node.style.color = firstVisible ? '#ffffff' : 'rgba(255, 255, 255, 0.82)';
      firstVisible = false;
      visibleLyrics.push(text);
    });
  } else {
    const allLines = lineNodes.map(n => (n.textContent || '').trim()).filter(Boolean);
    let lastCreditIdx = -1;
    for (let i = 0; i < Math.min(allLines.length, 8); i++) {
      if (creditRe.test(allLines[i])) lastCreditIdx = i;
    }

    const linesToShow = lastCreditIdx >= 0 ? Math.min(Math.max(lastCreditIdx + 2, 3), 6) : 3;
    if (wrapper && viewer && linesToShow > 2) {
      wrapper.classList.remove('lyrics-viewer-wrapper--two-line');
      wrapper.style.height = 'auto';
      wrapper.style.maxHeight = 'none';
      wrapper.style.overflow = 'visible';
      viewer.style.height = 'auto';
      viewer.style.maxHeight = 'none';
      viewer.style.overflow = 'visible';
      const content = document.querySelector('.track-lyrics-content');
      if (content) {
        content.style.transform = 'none';
      }
      lineNodes.forEach((node, idx) => {
        if (idx >= linesToShow) {
          node.style.display = 'none';
        } else {
          node.style.opacity = idx <= lastCreditIdx ? '1' : '0.45';
        }
      });
    }

    visibleLyrics = lineNodes
      .filter(n => getComputedStyle(n).display !== 'none')
      .map(n => (n.textContent || '').trim())
      .filter(Boolean);
  }

  const titleEl = document.querySelector('h1.title') || document.querySelector('.track-title');
  const artistEl = document.querySelector('.artist-name-max') || document.querySelector('.track-artist');
  const titleVisible = titleEl ? (titleEl.textContent || '').trim() : '';
  const artistVisible = artistEl ? (artistEl.textContent || '').trim() : '';

  const boxSelectors = [
    '.track-cover-entry',
    needsExpanded ? '.track-lyric-entry' : '.lyrics-viewer-wrapper',
    '.track-info-entry',
    '.track-progress-row',
    '.track-play-button-wrap',
  ];
  let minX = Infinity, minY = Infinity, maxX = -Infinity, maxY = -Infinity;
  for (const sel of boxSelectors) {
    const el = document.querySelector(sel);
    if (!el) continue;
    const rect = el.getBoundingClientRect();
    if (rect.width <= 0 || rect.height <= 0) continue;
    minX = Math.min(minX, rect.left);
    minY = Math.min(minY, rect.top);
    maxX = Math.max(maxX, rect.right);
    maxY = Math.max(maxY, rect.bottom);
  }

  if (!Number.isFinite(minX)) {
    return { error: 'no_core_player_elements' };
  }

  const vw = document.documentElement.clientWidth || window.innerWidth;
  const vh = document.documentElement.clientHeight || window.innerHeight;
  const pad = 40;
  const contentW = maxX - minX + pad * 2;
  const contentH = maxY - minY + pad * 2;
  let side = Math.ceil(Math.max(contentW, contentH));
  side = Math.min(side, vw, vh);
  const cx = (minX + maxX) / 2;
  const cy = (minY + maxY) / 2;
  let x = Math.round(cx - side / 2);
  let y = Math.round(cy - side / 2);
  x = Math.max(0, Math.min(x, vw - side));
  y = Math.max(0, Math.min(y, vh - side));

  return {
    titleVisible,
    artistVisible,
    visibleLyrics,
    ssrHasCredits: (lastHeadCreditIdx >= 0) || (tailCopyrightIndices.length > 0),
    ssrCount: ssrNodes.length,
    clip: { x, y, width: side, height: side, scale: 1 },
  };
})()
"""
