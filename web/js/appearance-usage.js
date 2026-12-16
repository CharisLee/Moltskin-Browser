/* Moltskin Control Panel Appearance (Theme/Accent/Font) & Usage Charts.
 * Extracted from web/i18n.js for clear separation of concerns.
 */
(function () {
  "use strict";

  function _getLang() {
    return (window.MoltskinI18n && window.MoltskinI18n.getLang) ? window.MoltskinI18n.getLang() : "zh-CN";
  }

  function _translate(text, lang) {
    if (window.MoltskinI18n && typeof window.MoltskinI18n.t === "function") {
      return window.MoltskinI18n.t(text, lang || _getLang());
    }
    return text;
  }

  const MODE_STORAGE_KEY = "moltskin_ui_mode";
  const ACCENT_STORAGE_KEY = "moltskin_ui_accent";
  const FONT_STORAGE_KEY = "moltskin_ui_font";
  const FONTSIZE_STORAGE_KEY = "moltskin_ui_font_size";
  const MODES = new Set(["light", "dark"]);
  const ACCENTS = new Set(["pine", "blue", "emerald", "violet", "amber", "rose", "slate"]);
  const FONTS = new Set(["sans", "system", "serif", "mono"]);
  const FONTSIZES = new Set(["sm", "md", "lg"]);

  let currentMode = "light";
  let currentAccent = "pine";
  let currentFont = "sans";
  let currentFontSize = "md";
  try {
    const legacy = localStorage.getItem("moltskin_ui_theme");
    const savedMode = localStorage.getItem(MODE_STORAGE_KEY);
    const savedAccent = localStorage.getItem(ACCENT_STORAGE_KEY);
    const savedFont = localStorage.getItem(FONT_STORAGE_KEY);
    const savedSize = localStorage.getItem(FONTSIZE_STORAGE_KEY);
    if (savedMode && MODES.has(savedMode)) currentMode = savedMode;
    else if (legacy === "obsidian") currentMode = "dark";
    if (savedAccent && ACCENTS.has(savedAccent)) currentAccent = savedAccent;
    else if (legacy && ACCENTS.has(legacy)) currentAccent = legacy;
    if (savedFont && FONTS.has(savedFont)) currentFont = savedFont;
    if (savedSize && FONTSIZES.has(savedSize)) currentFontSize = savedSize;
  } catch (_) {}

  function syncToggleButtons(attr, value) {
    const btns = document.querySelectorAll(`[${attr}]`);
    for (let i = 0; i < btns.length; i++) {
      const isActive = btns[i].getAttribute(attr) === value;
      btns[i].classList.toggle("active", isActive);
      btns[i].setAttribute("aria-checked", isActive ? "true" : "false");
    }
  }

  function applyAppearance() {
    if (currentMode === "dark") {
      document.documentElement.setAttribute("data-mode", "dark");
    } else {
      document.documentElement.removeAttribute("data-mode");
    }
    if (currentAccent === "pine") {
      document.documentElement.removeAttribute("data-accent");
    } else {
      document.documentElement.setAttribute("data-accent", currentAccent);
    }
    if (currentFont === "sans") {
      document.documentElement.removeAttribute("data-font");
    } else {
      document.documentElement.setAttribute("data-font", currentFont);
    }
    if (currentFontSize === "md") {
      document.documentElement.removeAttribute("data-font-size");
    } else {
      document.documentElement.setAttribute("data-font-size", currentFontSize);
    }
    const meta = document.querySelector('meta[name="theme-color"]');
    if (meta) meta.setAttribute("content", currentMode === "dark" ? "#0f141c" : "#f5f7fb");
    syncToggleButtons("data-mode-choice", currentMode);
    syncToggleButtons("data-accent-choice", currentAccent);
    syncToggleButtons("data-font-choice", currentFont);
    syncToggleButtons("data-fontsize-choice", currentFontSize);
  }

  function syncNativeChromeMode(mode) {
    if (typeof api !== "function") return;
    api("/settings", {
      method: "PUT",
      body: JSON.stringify({ ui_mode: mode }),
    }).catch(() => {});
  }

  function setMode(mode) {
    if (!MODES.has(mode)) return;
    currentMode = mode;
    try { localStorage.setItem(MODE_STORAGE_KEY, mode); } catch (_) {}
    applyAppearance();
    syncNativeChromeMode(mode);
  }

  function setAccent(accent) {
    if (!ACCENTS.has(accent)) return;
    currentAccent = accent;
    try { localStorage.setItem(ACCENT_STORAGE_KEY, accent); } catch (_) {}
    applyAppearance();
  }

  function setFont(font) {
    if (!FONTS.has(font)) return;
    currentFont = font;
    try { localStorage.setItem(FONT_STORAGE_KEY, font); } catch (_) {}
    applyAppearance();
  }

  function setFontSize(size) {
    if (!FONTSIZES.has(size)) return;
    currentFontSize = size;
    try { localStorage.setItem(FONTSIZE_STORAGE_KEY, size); } catch (_) {}
    applyAppearance();
  }

  function fmtNum(n) {
    const v = Number(n || 0);
    if (v >= 1000000) return (v / 1000000).toFixed(2).replace(/\.?0+$/, "") + "M";
    if (v >= 10000) return (v / 1000).toFixed(1).replace(/\.0$/, "") + "K";
    return v.toLocaleString();
  }

  const CX_COLORS = ["#4f8ff7", "#f59e0b", "#22c55e", "#ec4899", "#a855f7", "#14b8a6"];
  let usageDays = 7;
  let winGroup = "profile";
  let tokGroup = "model";

  const USAGE_LABELS_MAP = {
    "zh-CN": {
      today: "今日", input: "输入 Token", output: "输出 Token", calls: "次调用",
      running: "运行中", launches: "次", updatedPrefix: "更新于",
      winSub: "查看一段时间内各环境的启动频次与分布。",
      noData: "该时间段暂无记录", totalUnit: "总计",
    },
    "zh-TW": {
      today: "今日", input: "輸入 Token", output: "輸出 Token", calls: "次呼叫",
      running: "執行中", launches: "次", updatedPrefix: "更新於",
      winSub: "檢視一段時間內各環境的啟動頻次與分佈。",
      noData: "該時間段暫無記錄", totalUnit: "總計",
    },
    en: {
      today: "Today", input: "Input Tokens", output: "Output Tokens", calls: "calls",
      running: "Active", launches: "runs", updatedPrefix: "Updated",
      winSub: "Track browser profile launches and distribution over time.",
      noData: "No activity in this range", totalUnit: "Total",
    },
    ja: {
      today: "本日", input: "入力トークン", output: "出力トークン", calls: "回",
      running: "起動中", launches: "回", updatedPrefix: "更新",
      winSub: "期間ごとのプロファイル起動回数と分布を確認できます。",
      noData: "この期間の記録なし", totalUnit: "合計",
    },
    ko: {
      today: "오늘", input: "입력 토큰", output: "출력 토큰", calls: "회 호출",
      running: "실행 중", launches: "회", updatedPrefix: "업데이트",
      winSub: "기간별 브라우저 프로필 실행 빈도와 분포를 확인합니다.",
      noData: "이 기간에 기록이 없습니다", totalUnit: "합계",
    },
    ru: {
      today: "Сегодня", input: "Вход. токены", output: "Выход. токены", calls: "вызовов",
      running: "Активно", launches: "зап.", updatedPrefix: "Обновлено",
      winSub: "Частота запусков и распределение профилей за период.",
      noData: "Нет активности за выбранный период", totalUnit: "Всего",
    },
    pt: {
      today: "Hoje", input: "Tokens entrada", output: "Tokens saída", calls: "chamadas",
      running: "Ativas", launches: "usos", updatedPrefix: "Atualizado",
      winSub: "Veja os lançamentos e a distribuição de ambientes ao longo do tempo.",
      noData: "Sem atividade neste período", totalUnit: "Total",
    },
    vi: {
      today: "Hôm nay", input: "Token đầu vào", output: "Token đầu ra", calls: "lượt gọi",
      running: "Đang chạy", launches: "lần", updatedPrefix: "Cập nhật",
      winSub: "Theo dõi tần suất mở và phân bổ hồ sơ trình duyệt theo thời gian.",
      noData: "Chưa có hoạt động trong khoảng thời gian này", totalUnit: "Tổng",
    },
    de: {
      today: "Heute", input: "Eingabe-Tokens", output: "Ausgabe-Tokens", calls: "Aufrufe",
      running: "Aktiv", launches: "Starts", updatedPrefix: "Aktualisiert",
      winSub: "Profilstarts und Verteilung im Zeitverlauf verfolgen.",
      noData: "Keine Aktivität in diesem Zeitraum", totalUnit: "Gesamt",
    },
    es: {
      today: "Hoy", input: "Tokens entrada", output: "Tokens salida", calls: "llamadas",
      running: "Activas", launches: "usos", updatedPrefix: "Actualizado",
      winSub: "Consulta los inicios y la distribución de entornos en el tiempo.",
      noData: "Sin actividad en este periodo", totalUnit: "Total",
    },
    fr: {
      today: "Aujourd'hui", input: "Tokens entrée", output: "Tokens sortie", calls: "appels",
      running: "Actives", launches: "fois", updatedPrefix: "Mis à jour",
      winSub: "Consultez les lancements et la répartition des profils sur la période.",
      noData: "Aucune activité sur cette période", totalUnit: "Total",
    },
    tr: {
      today: "Bugün", input: "Giriş Token", output: "Çıkış Token", calls: "çağrı",
      running: "Aktif", launches: "açılış", updatedPrefix: "Güncellendi",
      winSub: "Zaman içinde tarayıcı profili açılışlarını ve dağılımını izleyin.",
      noData: "Bu dönemde etkinlik yok", totalUnit: "Toplam",
    },
    id: {
      today: "Hari ini", input: "Token Masuk", output: "Token Keluar", calls: "panggilan",
      running: "Aktif", launches: "kali", updatedPrefix: "Diperbarui",
      winSub: "Pantau frekuensi peluncuran dan distribusi profil dari waktu ke waktu.",
      noData: "Tidak ada aktivitas pada periode ini", totalUnit: "Total",
    },
    fa: {
      today: "امروز", input: "توکن ورودی", output: "توکن خروجی", calls: "فراخوانی",
      running: "فعال", launches: "اجرا", updatedPrefix: "بروزرسانی",
      winSub: "بررسی تعداد اجرا و توزیع پروفایل‌های مرورگر در بازه زمانی.",
      noData: "بدون فعالیت در این بازه", totalUnit: "مجموع",
    },
    ar: {
      today: "اليوم", input: "رموز الإدخال", output: "رموز الإخراج", calls: "نداء",
      running: "نشط", launches: "تشغيل", updatedPrefix: "محدّث",
      winSub: "تتبع مرات تشغيل ملفات المتصفح وتوزيعها عبر الزمن.",
      noData: "لا يوجد نشاط في هذه الفترة", totalUnit: "الإجمالي",
    },
    th: {
      today: "วันนี้", input: "โทเค็นขาเข้า", output: "โทเค็นขาออก", calls: "ครั้ง",
      running: "ทำงานอยู่", launches: "ครั้ง", updatedPrefix: "อัปเดต",
      winSub: "ติดตามจำนวนการเปิดโปรไฟล์เบราว์เซอร์และการกระจายตามช่วงเวลา",
      noData: "ไม่มีกิจกรรมในช่วงเวลานี้", totalUnit: "รวม",
    },
    uk: {
      today: "Сьогодні", input: "Вхідні токени", output: "Вихідні токени", calls: "викликів",
      running: "Активно", launches: "зап.", updatedPrefix: "Оновлено",
      winSub: "Частота запусків і розподіл профілів за вибраний період.",
      noData: "Немає активності за цей період", totalUnit: "Всього",
    },
    hi: {
      today: "आज", input: "इनपुट टोकन", output: "आउटपुट टोकन", calls: "कॉल",
      running: "सक्रिय", launches: "बार", updatedPrefix: "अपडेट",
      winSub: "समय के साथ ब्राउज़र प्रोफ़ाइल लॉन्च और वितरण देखें।",
      noData: "इस अवधि में कोई गतिविधि नहीं", totalUnit: "कुल",
    },
    pl: {
      today: "Dziś", input: "Tokeny wej.", output: "Tokeny wyj.", calls: "wywołań",
      running: "Aktywne", launches: "uruch.", updatedPrefix: "Zaktualizowano",
      winSub: "Śledź uruchomienia i rozkład profili przeglądarki w czasie.",
      noData: "Brak aktywności w tym okresie", totalUnit: "Suma",
    },
    it: {
      today: "Oggi", input: "Token input", output: "Token output", calls: "chiamate",
      running: "Attive", launches: "avvii", updatedPrefix: "Aggiornato",
      winSub: "Monitora gli avvii e la distribuzione dei profili nel tempo.",
      noData: "Nessuna attività in questo periodo", totalUnit: "Totale",
    },
  };

  function usageLabels() {
    return USAGE_LABELS_MAP[_getLang()] || USAGE_LABELS_MAP["zh-CN"];
  }

  const MONTH_NAMES = {
    en: ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"],
    es: ["ene", "feb", "mar", "abr", "may", "jun", "jul", "ago", "sep", "oct", "nov", "dic"],
    fr: ["janv.", "févr.", "mars", "avr.", "mai", "juin", "juil.", "août", "sept.", "oct.", "nov.", "déc."],
    pt: ["jan", "fev", "mar", "abr", "mai", "jun", "jul", "ago", "set", "out", "nov", "dez"],
    ru: ["янв.", "февр.", "мар.", "апр.", "мая", "июн.", "июл.", "авг.", "сент.", "окт.", "нояб.", "дек."],
    de: ["Jan.", "Feb.", "Mär.", "Apr.", "Mai", "Jun.", "Jul.", "Aug.", "Sep.", "Okt.", "Nov.", "Dez."],
    tr: ["Oca", "Şub", "Mar", "Nis", "May", "Haz", "Tem", "Ağu", "Eyl", "Eki", "Kas", "Ara"],
    id: ["Jan", "Feb", "Mar", "Apr", "Mei", "Jun", "Jul", "Agu", "Sep", "Okt", "Nov", "Des"],
    uk: ["січ.", "лют.", "бер.", "квіт.", "трав.", "черв.", "лип.", "серп.", "вер.", "жовт.", "лист.", "груд."],
    pl: ["sty", "lut", "mar", "kwi", "maj", "cze", "lip", "sie", "wrz", "paź", "lis", "gru"],
    it: ["gen", "feb", "mar", "apr", "mag", "giu", "lug", "ago", "set", "ott", "nov", "dic"],
    th: ["ม.ค.", "ก.พ.", "มี.ค.", "เม.ย.", "พ.ค.", "มิ.ย.", "ก.ค.", "ส.ค.", "ก.ย.", "ต.ค.", "พ.ย.", "ธ.ค."],
    hi: ["जन", "फ़र", "मार्च", "अप्रैल", "मई", "जून", "जुल", "अग", "सित", "अक्टू", "नव", "दिस"],
  };

  function fmtShortDate(isoDate) {
    if (!isoDate || isoDate.length < 10) return isoDate || "";
    const m = parseInt(isoDate.slice(5, 7), 10);
    const d = parseInt(isoDate.slice(8, 10), 10);
    if (_getLang() === "zh-CN" || _getLang() === "zh-TW" || _getLang() === "ja") return `${m}月${d}日`;
    if (_getLang() === "ko") return `${m}월 ${d}일`;
    if (_getLang() === "vi" || _getLang() === "fa" || _getLang() === "ar") return `${m}/${d}`;
    const arr = MONTH_NAMES[_getLang()];
    if (arr) {
      return _getLang() === "en" ? `${arr[Math.max(0, m - 1)]} ${d}` : `${d} ${arr[Math.max(0, m - 1)]}`;
    }
    return `${MONTH_NAMES.en[Math.max(0, m - 1)]} ${d}`;
  }

  function fmtSlashDate(isoDate) {
    if (!isoDate || isoDate.length < 10) return isoDate || "";
    return `${isoDate.slice(0, 4)}/${parseInt(isoDate.slice(5, 7), 10)}/${parseInt(isoDate.slice(8, 10), 10)}`;
  }

  function fmtUpdatedUtc(isoTs) {
    if (!isoTs || isoTs.length < 16) return "";
    return `${fmtShortDate(isoTs.slice(0, 10))} UTC ${isoTs.slice(11, 16)}`;
  }

  function niceMax(rawMax) {
    if (!rawMax || rawMax <= 0) return 3;
    if (rawMax <= 3) return 3;
    const exp = Math.pow(10, Math.floor(Math.log10(rawMax)));
    const frac = rawMax / exp;
    let nice = 1;
    if (frac <= 1.2) nice = 1.2;
    else if (frac <= 1.5) nice = 1.5;
    else if (frac <= 2) nice = 2;
    else if (frac <= 3) nice = 3;
    else if (frac <= 5) nice = 5;
    else if (frac <= 7.5) nice = 7.5;
    else nice = 10;
    const top = Math.ceil((nice * exp) / 3) * 3;
    return Math.max(3, top);
  }

  function svgEl(tag, attrs) {
    const el = document.createElementNS("http://www.w3.org/2000/svg", tag);
    if (attrs) {
      Object.keys(attrs).forEach((k) => el.setAttribute(k, String(attrs[k])));
    }
    return el;
  }

  function showChartTooltip(ttEl, wrapEl, clientX, dateStr, items, unit) {
    if (!ttEl || !wrapEl) return;
    ttEl.textContent = "";
    const dEl = document.createElement("div");
    dEl.className = "cx-tt-date";
    dEl.textContent = fmtShortDate(dateStr);
    ttEl.appendChild(dEl);
    items.forEach((it) => {
      const row = document.createElement("div");
      row.className = "cx-tt-row";
      const nm = document.createElement("span");
      nm.className = "cx-tt-name";
      const dot = document.createElement("span");
      dot.className = "cx-tt-dot";
      dot.style.background = it.color;
      nm.append(dot, document.createTextNode(it.label));
      const val = document.createElement("span");
      val.className = "cx-tt-val";
      val.textContent = unit ? `${fmtNum(it.value)} ${unit}` : fmtNum(it.value);
      row.append(nm, val);
      ttEl.appendChild(row);
    });
    const rect = wrapEl.getBoundingClientRect();
    let left = clientX - rect.left + 14;
    if (left + 185 > rect.width) left = Math.max(8, clientX - rect.left - 190);
    ttEl.style.left = `${left}px`;
    ttEl.classList.add("show");
  }

  function renderStackedBarChart(svg, ttEl, wrapEl, dates, series, unit, totalLabel) {
    if (!svg) return;
    svg.textContent = "";
    const W = 760, H = 176, padL = 38, padR = 14, padT = 12, padB = 26;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const n = Math.max(1, dates.length);

    const dayTotals = dates.map((_, i) => series.reduce((s, ser) => s + Number((ser.values || [])[i] || 0), 0));
    const maxVal = niceMax(Math.max(0, ...dayTotals));

    for (let t = 0; t <= 3; t++) {
      const v = Math.round((maxVal * t) / 3);
      const y = padT + plotH - (plotH * t) / 3;
      svg.appendChild(svgEl("line", { x1: padL, y1: y, x2: W - padR, y2: y, class: "cx-grid-line" }));
      const txt = svgEl("text", { x: padL - 8, y: y + 4, "text-anchor": "end", class: "cx-axis-text" });
      txt.textContent = fmtNum(v);
      svg.appendChild(txt);
    }

    const slotW = plotW / n;
    const barW = Math.max(8, Math.min(n > 10 ? 14 : 32, slotW * 0.56));

    dates.forEach((d, i) => {
      const cx = padL + slotW * (i + 0.5);
      const bx = cx - barW / 2;

      const band = svgEl("rect", { x: padL + slotW * i, y: padT, width: slotW, height: plotH, class: "cx-hover-band" });
      const activeItems = series
        .map((ser, si) => ({ label: ser.label, color: CX_COLORS[si % CX_COLORS.length], value: Number((ser.values || [])[i] || 0) }))
        .filter((x) => x.value > 0);
      band.addEventListener("mousemove", (ev) => {
        const list = activeItems.length ? activeItems : [{ label: unit || totalLabel || "Total", color: CX_COLORS[0], value: 0 }];
        showChartTooltip(ttEl, wrapEl, ev.clientX, d, list, unit);
      });
      band.addEventListener("mouseleave", () => { if (ttEl) ttEl.classList.remove("show"); });
      svg.appendChild(band);

      let accH = 0;
      const nonZero = series
        .map((ser, si) => ({ val: Number((ser.values || [])[i] || 0), color: CX_COLORS[si % CX_COLORS.length] }))
        .filter((s) => s.val > 0);

      nonZero.forEach((seg, idx) => {
        const segH = Math.max(2, (seg.val / maxVal) * plotH);
        const y = padT + plotH - accH - segH;
        const isTop = idx === nonZero.length - 1;
        svg.appendChild(svgEl("rect", {
          x: bx, y, width: barW, height: Math.max(1.5, segH - (isTop ? 0 : 1)),
          rx: isTop ? 3 : 1, ry: isTop ? 3 : 1,
          fill: seg.color, opacity: "0.88", "pointer-events": "none",
        }));
        accH += segH;
      });
    });

    const tickIndices = n >= 3 ? [0, Math.floor((n - 1) / 2), n - 1] : [0, n - 1];
    tickIndices.forEach((idx, pos) => {
      const x = padL + slotW * (idx + 0.5);
      const anchor = pos === 0 ? "start" : (pos === tickIndices.length - 1 ? "end" : "middle");
      const tx = pos === 0 ? padL : (pos === tickIndices.length - 1 ? W - padR : x);
      const txt = svgEl("text", { x: tx, y: H - 6, "text-anchor": anchor, class: "cx-axis-text" });
      txt.textContent = fmtShortDate(dates[idx]);
      svg.appendChild(txt);
    });
  }

  function renderMultiLineChart(svg, ttEl, wrapEl, dates, series) {
    if (!svg) return;
    svg.textContent = "";
    const W = 760, H = 176, padL = 38, padR = 14, padT = 12, padB = 26;
    const plotW = W - padL - padR;
    const plotH = H - padT - padB;
    const n = Math.max(1, dates.length);

    let rawMax = 0;
    series.forEach((ser) => {
      (ser.values || []).forEach((v) => { if (Number(v || 0) > rawMax) rawMax = Number(v || 0); });
    });
    const maxVal = niceMax(rawMax);

    for (let t = 0; t <= 3; t++) {
      const v = Math.round((maxVal * t) / 3);
      const y = padT + plotH - (plotH * t) / 3;
      svg.appendChild(svgEl("line", { x1: padL, y1: y, x2: W - padR, y2: y, class: "cx-grid-line" }));
      const txt = svgEl("text", { x: padL - 8, y: y + 4, "text-anchor": "end", class: "cx-axis-text" });
      txt.textContent = fmtNum(v);
      svg.appendChild(txt);
    }

    const xAt = (i) => (n <= 1 ? padL + plotW / 2 : padL + (plotW * i) / (n - 1));
    const yAt = (v) => padT + plotH - (Math.min(maxVal, Math.max(0, Number(v || 0))) / maxVal) * plotH;

    series.forEach((ser, si) => {
      const color = CX_COLORS[si % CX_COLORS.length];
      const pts = dates.map((_, i) => `${xAt(i).toFixed(1)},${yAt((ser.values || [])[i] || 0).toFixed(1)}`).join(" ");
      svg.appendChild(svgEl("polyline", {
        points: pts, fill: "none", stroke: color, "stroke-width": "2",
        "stroke-linejoin": "round", "stroke-linecap": "round", "pointer-events": "none",
      }));
    });

    const crosshair = svgEl("line", {
      x1: 0, y1: padT, x2: 0, y2: padT + plotH,
      stroke: "var(--border)", "stroke-width": "1", "stroke-dasharray": "3 3",
      opacity: "0", "pointer-events": "none",
    });
    svg.appendChild(crosshair);

    const slotW = plotW / n;
    dates.forEach((d, i) => {
      const cx = xAt(i);
      const bandX = i === 0 ? padL : cx - slotW / 2;
      const bandW = i === 0 || i === n - 1 ? slotW / 2 : slotW;
      const band = svgEl("rect", { x: bandX, y: padT, width: Math.max(6, bandW), height: plotH, class: "cx-hover-band" });
      band.addEventListener("mousemove", (ev) => {
        crosshair.setAttribute("x1", cx);
        crosshair.setAttribute("x2", cx);
        crosshair.setAttribute("opacity", "1");
        const items = series.map((ser, si) => ({
          label: ser.label, color: CX_COLORS[si % CX_COLORS.length], value: Number((ser.values || [])[i] || 0),
        }));
        showChartTooltip(ttEl, wrapEl, ev.clientX, d, items, "");
      });
      band.addEventListener("mouseleave", () => {
        crosshair.setAttribute("opacity", "0");
        if (ttEl) ttEl.classList.remove("show");
      });
      svg.appendChild(band);
    });

    const tickIndices = n >= 3 ? [0, Math.floor((n - 1) / 2), n - 1] : [0, n - 1];
    tickIndices.forEach((idx, pos) => {
      const anchor = pos === 0 ? "start" : (pos === tickIndices.length - 1 ? "end" : "middle");
      const tx = pos === 0 ? padL : (pos === tickIndices.length - 1 ? W - padR : xAt(idx));
      const txt = svgEl("text", { x: tx, y: H - 6, "text-anchor": anchor, class: "cx-axis-text" });
      txt.textContent = fmtShortDate(dates[idx]);
      svg.appendChild(txt);
    });
  }

  function syncUsageToggleUI() {
    document.querySelectorAll("[data-usage-days]").forEach((b) => {
      b.classList.toggle("active", Number(b.getAttribute("data-usage-days")) === usageDays);
    });
    document.querySelectorAll("[data-win-group]").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-win-group") === winGroup);
    });
    document.querySelectorAll("[data-tok-group]").forEach((b) => {
      b.classList.toggle("active", b.getAttribute("data-tok-group") === tokGroup);
    });
  }

  let lastUsageData = null;
  function renderUsageSummary(data) {
    if (!data) return;
    lastUsageData = data;
    syncUsageToggleUI();
    const L = usageLabels();
    const dates = data.dates || [];
    const setEl = (id, text) => { const el = document.getElementById(id); if (el) el.textContent = text; };

    const win = data.windows || {};
    const wRange = Number(win.range_total != null ? win.range_total : win.total_launches || 0);
    const wToday = Number(win.today_launches || 0);
    const wLimit = Math.max(1, Number(win.daily_limit || 20000));
    const wRun = Number(win.running_count || 0);

    const upd = fmtUpdatedUtc(data.updated_at || "");
    setEl("usageWinSubtitle", upd ? `${L.winSub} ${L.updatedPrefix} ${upd}` : L.winSub);
    setEl("usageWinTotal", fmtNum(wRange));
    setEl("usageWinToday", `${L.today} ${fmtNum(wToday)} / ${fmtNum(wLimit)}`);
    if (dates.length >= 2) {
      setEl("usageDateRange", `${fmtSlashDate(dates[0])} – ${fmtSlashDate(dates[dates.length - 1])}`);
    }

    const runEl = document.getElementById("usageWinRunning");
    if (runEl) {
      runEl.textContent = "";
      runEl.classList.toggle("live", wRun > 0);
      if (wRun > 0) {
        const dot = document.createElement("span");
        dot.className = "cx-live-dot";
        runEl.appendChild(dot);
      }
      runEl.appendChild(document.createTextNode(`${L.running} ${wRun}`));
    }

    const rawWinSeries = winGroup === "platform" ? (win.daily_by_platform || []) : (win.daily_by_profile || []);
    const winSeries = rawWinSeries.map((s) => ({ ...s, label: _translate(String(s.label || ""), _getLang()) }));
    renderStackedBarChart(
      document.getElementById("usageWinChart"),
      document.getElementById("usageWinTooltip"),
      document.getElementById("usageWinChartWrap"),
      dates,
      winSeries,
      L.launches,
      L.totalUnit,
    );

    const bdEl = document.getElementById("usageWinBreakdown");
    if (bdEl) {
      bdEl.textContent = "";
      if (!winSeries.length) {
        const empty = document.createElement("div");
        empty.className = "cx-kpi-meta";
        empty.textContent = L.noData;
        bdEl.appendChild(empty);
      } else {
        const sumAll = Math.max(1, winSeries.reduce((s, it) => s + Number(it.total || 0), 0));
        winSeries.forEach((it, idx) => {
          const pct = (Number(it.total || 0) / sumAll) * 100;
          const pctStr = pct > 0 && pct < 0.1 ? "<0.1%" : `${pct.toFixed(1).replace(/\.0$/, "")}%`;
          const cell = document.createElement("div");
          cell.className = "cx-bd-item";
          const bar = document.createElement("div");
          bar.className = "cx-bd-bar";
          bar.style.background = CX_COLORS[idx % CX_COLORS.length];
          const body = document.createElement("div");
          body.className = "cx-bd-body";
          const nm = document.createElement("div");
          nm.className = "cx-bd-name";
          nm.textContent = it.label;
          nm.title = it.label;
          const val = document.createElement("div");
          val.className = "cx-bd-val";
          val.textContent = pctStr;
          const sub = document.createElement("span");
          sub.className = "cx-bd-sub";
          sub.textContent = `${fmtNum(it.total)} ${L.launches}`;
          val.appendChild(sub);
          body.append(nm, val);
          cell.append(bar, body);
          bdEl.appendChild(cell);
        });
      }
    }

    const tok = data.tokens || {};
    const tot = tok.total || { input: 0, output: 0, total: 0, calls: 0 };
    const day = tok.today || { input: 0, output: 0, total: 0, calls: 0 };
    const tRange = Number(tok.range_total != null ? tok.range_total : tot.total || 0);

    setEl("usageTokensTotal", fmtNum(tRange));
    setEl("usageTokensMeta", `${fmtNum(tot.calls)} ${L.calls} · ${L.today} ${fmtNum(day.total)}`);

    const rawModels = tok.daily_by_model || [];
    const ioSeries = (tok.daily_io || [
      { key: "input", label: L.input, total: 0, values: dates.map(() => 0) },
      { key: "output", label: L.output, total: 0, values: dates.map(() => 0) },
    ]).map((s) => ({
      ...s,
      label: s.key === "input" ? L.input : (s.key === "output" ? L.output : s.label),
    }));
    const tokSeries = ((tokGroup === "model" && rawModels.length) ? rawModels : ioSeries).map((s) => ({
      ...s,
      label: _translate(String(s.label || ""), _getLang()),
    }));

    renderMultiLineChart(
      document.getElementById("usageTokChart"),
      document.getElementById("usageTokTooltip"),
      document.getElementById("usageTokChartWrap"),
      dates,
      tokSeries,
    );

    const legEl = document.getElementById("usageTokLegend");
    if (legEl) {
      legEl.textContent = "";
      tokSeries.forEach((ser, idx) => {
        const item = document.createElement("span");
        item.className = "cx-leg-item";
        const dot = document.createElement("span");
        dot.className = "cx-leg-dot";
        dot.style.background = CX_COLORS[idx % CX_COLORS.length];
        const val = document.createElement("span");
        val.className = "cx-leg-val";
        val.textContent = fmtNum(ser.total || 0);
        item.append(dot, document.createTextNode(ser.label), val);
        legEl.appendChild(item);
      });
    }
  }

  async function loadUsageSummary() {
    const token = window.__MOLTSKIN_API_TOKEN__ || "";
    const btn = document.getElementById("usageRefreshBtn");
    if (btn) btn.classList.add("spinning");
    try {
      const resp = await fetch(`/api/v1/usage/summary?days=${usageDays}`, {
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (!resp.ok) return;
      const body = await resp.json();
      if (body && body.data) renderUsageSummary(body.data);
    } catch (_) {
    } finally {
      if (btn) setTimeout(() => btn.classList.remove("spinning"), 320);
    }
  }

  async function resetUsageTokens() {
    const token = window.__MOLTSKIN_API_TOKEN__ || "";
    try {
      const resp = await fetch("/api/v1/usage/reset-tokens", {
        method: "POST",
        headers: token ? { Authorization: `Bearer ${token}` } : {},
      });
      if (resp.ok) loadUsageSummary();
    } catch (_) {}
  }


  applyAppearance();

  function initAppearanceAndUsage() {
    applyAppearance();
    document.addEventListener("click", (ev) => {
      const target = ev.target;
      if (!target || !target.closest) return;
      const modeBtn = target.closest("[data-mode-choice]");
      if (modeBtn) { setMode(modeBtn.getAttribute("data-mode-choice")); return; }
      const accentBtn = target.closest("[data-accent-choice]");
      if (accentBtn) { setAccent(accentBtn.getAttribute("data-accent-choice")); return; }
      const fontBtn = target.closest("[data-font-choice]");
      if (fontBtn) { setFont(fontBtn.getAttribute("data-font-choice")); return; }
      const sizeBtn = target.closest("[data-fontsize-choice]");
      if (sizeBtn) { setFontSize(sizeBtn.getAttribute("data-fontsize-choice")); return; }
      if (target.closest("#usageRefreshBtn")) { loadUsageSummary(); return; }
      if (target.closest("#usageResetTokensBtn")) { resetUsageTokens(); return; }
      const daysBtn = target.closest("[data-usage-days]");
      if (daysBtn) {
        const d = Number(daysBtn.getAttribute("data-usage-days")) === 30 ? 30 : 7;
        if (d !== usageDays) {
          usageDays = d;
          syncUsageToggleUI();
          loadUsageSummary();
        }
        return;
      }
      const winGrpBtn = target.closest("[data-win-group]");
      if (winGrpBtn) {
        winGroup = winGrpBtn.getAttribute("data-win-group") === "platform" ? "platform" : "profile";
        if (lastUsageData) renderUsageSummary(lastUsageData);
        return;
      }
      const tokGrpBtn = target.closest("[data-tok-group]");
      if (tokGrpBtn) {
        tokGroup = tokGrpBtn.getAttribute("data-tok-group") === "io" ? "io" : "model";
        if (lastUsageData) renderUsageSummary(lastUsageData);
        return;
      }
    });
    window.addEventListener("hashchange", () => {
      if ((location.hash || "").includes("settings")) loadUsageSummary();
    });
    window.addEventListener("moltskin:langchange", () => {
      try {
        renderUsageSummary(lastUsageData || { dates: [], windows: { daily_limit: 20000 }, tokens: {} });
      } catch (_) {}
    });
    try {
      renderUsageSummary(lastUsageData || { dates: [], windows: { daily_limit: 20000 }, tokens: {} });
    } catch (_) {}
    loadUsageSummary();
    syncNativeChromeMode(currentMode);
  }

  window.MoltskinAppearance = {
    getMode: () => currentMode,
    setMode,
    getAccent: () => currentAccent,
    setAccent,
    getFont: () => currentFont,
    setFont,
    getFontSize: () => currentFontSize,
    setFontSize,
    refreshUsage: loadUsageSummary,
  };

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", initAppearanceAndUsage);
  } else {
    initAppearanceAndUsage();
  }
})();
