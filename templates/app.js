(() => {
  const SAVED_KEY = "hacksearch_saved_events_v1";
  const THEME_KEY = "hacksearch_theme_v3";
  const VIEW_KEY = "hacksearch_view_v1";
  const MS_PER_DAY = 86400000;
  const reducedMotion = window.matchMedia && window.matchMedia("(prefers-reduced-motion: reduce)").matches;

  const elGrid = document.getElementById("events-grid");
  const elTabs = document.getElementById("category-tabs");
  const elChips = document.getElementById("quick-chips");
  const elSearch = document.getElementById("search-input");
  const elCount = document.getElementById("results-count");
  const elThemeBtn = document.getElementById("theme-toggle");
  const elGridBtn = document.getElementById("view-grid-btn");
  const elListBtn = document.getElementById("view-list-btn");
  const elTocCats = document.getElementById("toc-categories");
  const elTocFilters = document.getElementById("toc-filters");
  const elEmpty = document.getElementById("empty-state");
  const elEmptyMsg = document.getElementById("empty-state-msg");
  const elResetBtn = document.getElementById("reset-filters-btn");

  const pad2 = n => String(n).padStart(2, "0");

  function parseIsoDate(raw) {
    if (!raw) return null;
    const m = raw.match(/^(\d{4})-(\d{2})-(\d{2})/);
    if (!m) return null;
    return new Date(Number(m[1]), Number(m[2]) - 1, Number(m[3]));
  }

  // Client-side mid-day expiry & status guard over pre-rendered cards
  const now = new Date();
  const todayStart = new Date(now.getFullYear(), now.getMonth(), now.getDate());
  const allCards = Array.from(document.querySelectorAll("[data-card]")).filter(card => {
    const due = parseIsoDate(card.dataset.deadline);
    const end = parseIsoDate(card.dataset.end);
    const start = parseIsoDate(card.dataset.start);
    if ((due && due < todayStart) || (end && end < todayStart) || (!due && !end && start && start < todayStart)) {
      card.remove();
      return false;
    }
    const days = dt => (dt ? Math.round((dt - todayStart) / MS_PER_DAY) : null);
    const dDue = days(due);
    const dEnd = days(end);
    const dStart = days(start);
    const badge = card.querySelector("[data-status-badge]");
    const cdEl = card.querySelector("[data-countdown]");
    const targetDelta = dDue ?? dEnd ?? dStart;
    if (cdEl && targetDelta !== null && targetDelta >= 0) {
      cdEl.hidden = false;
      cdEl.textContent =
        targetDelta === 0
          ? "Due today"
          : targetDelta === 1
            ? "1d left"
            : targetDelta <= 60
              ? `${targetDelta}d left`
              : `${Math.max(2, Math.round(targetDelta / 30))}mo left`;
    }
    if ((dDue !== null && dDue <= 7) || (dEnd !== null && dEnd <= 7) || (dStart !== null && dStart >= 0 && dStart <= 7)) {
      card.dataset.status = "closing_soon";
      if (badge) {
        badge.textContent = "Closing Soon";
        badge.classList.add("closing");
      }
    } else if (start && end && start <= todayStart && todayStart <= end) {
      card.dataset.status = "ongoing";
      if (badge) badge.textContent = "Ongoing";
    }
    card._searchText = (card.dataset.search || card.textContent || "").toLowerCase();
    return true;
  });

  let savedIds = new Set();
  try {
    savedIds = new Set(JSON.parse(localStorage.getItem(SAVED_KEY) || "[]"));
  } catch {}

  const state = {
    query: "",
    category: "all",
    chip: "all",
    view: localStorage.getItem(VIEW_KEY) === "list" ? "list" : "grid",
  };

  function persistSaved() {
    try {
      localStorage.setItem(SAVED_KEY, JSON.stringify([...savedIds]));
    } catch {}
  }

  function withViewTransition(fn) {
    if (!reducedMotion && typeof document.startViewTransition === "function") {
      document.startViewTransition(fn);
    } else {
      fn();
    }
  }

  function animateLedgerStat(id, target) {
    const el = document.getElementById(id);
    if (!el) return;
    if (reducedMotion || target <= 0) {
      el.textContent = pad2(target);
      return;
    }
    const duration = 420;
    const startTs = performance.now();
    const tick = ts => {
      const progress = Math.min(1, (ts - startTs) / duration);
      const eased = 1 - Math.pow(1 - progress, 3);
      el.textContent = pad2(Math.round(target * eased));
      if (progress < 1) requestAnimationFrame(tick);
    };
    requestAnimationFrame(tick);
  }

  function applyTheme(theme) {
    if (theme === "light") {
      document.documentElement.setAttribute("data-theme", "light");
      elThemeBtn.textContent = "INK";
    } else {
      document.documentElement.removeAttribute("data-theme");
      elThemeBtn.textContent = "PAPER";
    }
  }

  function applyView(view, animate = false) {
    const update = () => {
      state.view = view;
      localStorage.setItem(VIEW_KEY, view);
      elGrid.classList.toggle("view-grid", view === "grid");
      elGrid.classList.toggle("view-list", view === "list");
      elGridBtn.classList.toggle("active", view === "grid");
      elListBtn.classList.toggle("active", view === "list");
    };
    if (animate) {
      withViewTransition(update);
    } else {
      update();
    }
  }

  function centerInStrip(container, selector) {
    const activeEl = container.querySelector(selector);
    if (!activeEl || container.scrollWidth <= container.clientWidth) return;
    const targetLeft = activeEl.offsetLeft - (container.clientWidth - activeEl.offsetWidth) / 2;
    container.scrollTo({ left: Math.max(0, targetLeft), behavior: "smooth" });
  }

  function matchesChip(card, chip) {
    if (chip === "new") return card.dataset.new === "1";
    if (chip === "closing") return card.dataset.status === "closing_soon";
    if (chip === "africa") return card.dataset.africa === "1";
    if (chip === "online") return card.dataset.format === "online";
    if (chip === "saved") return savedIds.has(card.dataset.id);
    return true;
  }

  function matchesQuery(card, q) {
    if (!q) return true;
    const hay = card._searchText || "";
    return q.split(/\s+/).every(token => hay.includes(token));
  }

  let initialLedgerAnimated = false;

  function syncCountsAndButtons() {
    const setTxt = (id, val) => {
      const el = document.getElementById(id);
      if (el) el.textContent = val;
    };
    const newCount = allCards.filter(c => c.dataset.new === "1").length;
    const closingCount = allCards.filter(c => c.dataset.status === "closing_soon").length;
    const africaCount = allCards.filter(c => c.dataset.africa === "1").length;
    const onlineCount = allCards.filter(c => c.dataset.format === "online").length;
    const savedCount = allCards.filter(c => savedIds.has(c.dataset.id)).length;

    if (!initialLedgerAnimated) {
      initialLedgerAnimated = true;
      animateLedgerStat("stat-active", allCards.length);
      animateLedgerStat("stat-new", newCount);
      animateLedgerStat("stat-closing", closingCount);
      animateLedgerStat("stat-africa", africaCount);
    } else {
      setTxt("stat-active", pad2(allCards.length));
      setTxt("stat-new", pad2(newCount));
      setTxt("stat-closing", pad2(closingCount));
      setTxt("stat-africa", pad2(africaCount));
    }
    setTxt("toc-total", String(allCards.length));

    const chipCounts = {
      new: newCount,
      closing: closingCount,
      africa: africaCount,
      online: onlineCount,
      saved: savedCount,
    };
    for (const [key, val] of Object.entries(chipCounts)) {
      document.querySelectorAll(`[data-chip-count="${key}"], [data-toc-chip-count="${key}"]`).forEach(el => {
        el.textContent = pad2(val);
      });
    }

    document.querySelectorAll("[data-cat]").forEach(btn => {
      const key = btn.dataset.cat;
      const active = state.category === key;
      btn.classList.toggle("active", active);
      btn.setAttribute("aria-selected", String(active));
      const count = key === "all" ? allCards.length : allCards.filter(c => c.dataset.category === key).length;
      document.querySelectorAll(`[data-cat-count="${key}"], [data-toc-cat-count="${key}"]`).forEach(el => {
        el.textContent = pad2(count);
      });
    });

    document.querySelectorAll("[data-chip]").forEach(btn => {
      btn.classList.toggle("active", state.chip === btn.dataset.chip);
    });

    allCards.forEach(card => {
      const isSaved = savedIds.has(card.dataset.id);
      card.querySelectorAll("[data-save-id]").forEach(btn => {
        btn.classList.toggle("saved", isSaved);
        btn.textContent = isSaved ? "SAVED" : "SAVE";
      });
    });
  }

  function renderFilterState(retriggerCascade = false) {
    const q = state.query.trim().toLowerCase();
    let visibleIdx = 0;
    const visibleCards = [];

    for (const card of allCards) {
      const catOk = state.category === "all" || card.dataset.category === state.category;
      const show = catOk && matchesChip(card, state.chip) && matchesQuery(card, q);
      card.hidden = !show;
      card.classList.remove("is-lead");
      if (show) {
        card.style.setProperty("--stagger", String(Math.min(visibleIdx, 9)));
        if (retriggerCascade && !reducedMotion) {
          card.classList.remove("re-entering");
          void card.offsetWidth;
          card.classList.add("re-entering");
        }
        visibleIdx += 1;
        visibleCards.push(card);
        const numEl = card.querySelector("[data-idx-num]");
        if (numEl) numEl.textContent = pad2(visibleIdx);
      }
    }

    if (visibleCards.length > 2) {
      visibleCards[0].classList.add("is-lead");
    }

    elCount.textContent = `SHOWING ${pad2(visibleCards.length)} OF ${pad2(allCards.length)}`;
    if (elEmpty) {
      elEmpty.hidden = visibleCards.length > 0;
      if (!visibleCards.length && allCards.length > 0 && elEmptyMsg && elResetBtn) {
        elEmptyMsg.textContent = "NO ENTRIES MATCH YOUR ACTIVE QUERY OR FILTER SELECTION.";
        elResetBtn.hidden = false;
      }
    }
  }

  applyTheme(localStorage.getItem(THEME_KEY) || "dark");
  applyView(state.view, false);

  elThemeBtn.addEventListener("click", () => {
    const next = document.documentElement.getAttribute("data-theme") === "light" ? "dark" : "light";
    localStorage.setItem(THEME_KEY, next);
    applyTheme(next);
  });

  elGridBtn.addEventListener("click", () => applyView("grid", true));
  elListBtn.addEventListener("click", () => applyView("list", true));

  document.addEventListener("keydown", e => {
    if (e.key === "/" && document.activeElement !== elSearch && !e.metaKey && !e.ctrlKey) {
      e.preventDefault();
      elSearch.focus();
    } else if (e.key === "Escape" && document.activeElement === elSearch) {
      if (elSearch.value) {
        elSearch.value = "";
        state.query = "";
        renderFilterState(true);
      } else {
        elSearch.blur();
      }
    }
  });

  elTabs.addEventListener("click", e => {
    const btn = e.target.closest("[data-cat]");
    if (!btn || state.category === btn.dataset.cat) return;
    state.category = btn.dataset.cat;
    syncCountsAndButtons();
    centerInStrip(elTabs, ".tab-btn.active");
    renderFilterState(true);
  });

  elChips.addEventListener("click", e => {
    const btn = e.target.closest("[data-chip]");
    if (!btn || state.chip === btn.dataset.chip) return;
    state.chip = btn.dataset.chip;
    syncCountsAndButtons();
    centerInStrip(elChips, ".chip-btn.active");
    renderFilterState(true);
  });

  elTocCats.addEventListener("click", e => {
    const btn = e.target.closest("[data-toc-cat]");
    if (!btn) return;
    state.category = btn.dataset.tocCat;
    state.chip = "all";
    syncCountsAndButtons();
    renderFilterState(true);
    window.scrollTo({ top: 0, behavior: reducedMotion ? "auto" : "smooth" });
  });

  elTocFilters.addEventListener("click", e => {
    const btn = e.target.closest("[data-toc-chip]");
    if (!btn) return;
    state.category = "all";
    state.chip = btn.dataset.tocChip;
    syncCountsAndButtons();
    renderFilterState(true);
    window.scrollTo({ top: 0, behavior: reducedMotion ? "auto" : "smooth" });
  });

  elSearch.addEventListener("input", e => {
    state.query = e.target.value;
    renderFilterState(false);
  });

  elGrid.addEventListener("click", e => {
    if (e.target.id === "reset-filters-btn") {
      state.query = "";
      state.category = "all";
      state.chip = "all";
      elSearch.value = "";
      syncCountsAndButtons();
      renderFilterState(true);
      return;
    }
    const tagBtn = e.target.closest("[data-tag-filter]");
    if (tagBtn) {
      const tag = tagBtn.dataset.tagFilter;
      elSearch.value = tag;
      state.query = tag;
      renderFilterState(true);
      elSearch.focus();
      return;
    }
    const btn = e.target.closest("[data-save-id]");
    if (!btn) return;
    const id = btn.dataset.saveId;
    if (savedIds.has(id)) {
      savedIds.delete(id);
    } else {
      savedIds.add(id);
    }
    persistSaved();
    syncCountsAndButtons();
    if (!reducedMotion) {
      btn.classList.remove("just-saved");
      void btn.offsetWidth;
      btn.classList.add("just-saved");
    }
    if (state.chip === "saved") {
      renderFilterState(true);
    }
  });

  syncCountsAndButtons();
  renderFilterState(false);
})();
