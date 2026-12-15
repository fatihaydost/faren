(() => {
  "use strict";

  const root = document.documentElement;
  const reduceMotion = window.matchMedia("(prefers-reduced-motion: reduce)");

  /** WAI-ARIA tabs: click, arrow keys, Home and End. Returns select(index). */
  function tablist(list, onSelect) {
    const tabs = Array.from(list.querySelectorAll('[role="tab"]'));
    const vertical = list.getAttribute("aria-orientation") === "vertical";
    const select = (index, fromUser) => {
      tabs.forEach((tab, i) => {
        const on = i === index;
        tab.setAttribute("aria-selected", String(on));
        tab.tabIndex = on ? 0 : -1;
        const panel = document.getElementById(tab.getAttribute("aria-controls"));
        if (panel) panel.hidden = !on;
      });
      if (onSelect) onSelect(index, fromUser);
    };
    tabs.forEach((tab, i) => {
      tab.addEventListener("click", () => select(i, true));
      tab.addEventListener("keydown", (event) => {
        const next = vertical ? "ArrowDown" : "ArrowRight";
        const prev = vertical ? "ArrowUp" : "ArrowLeft";
        let target = null;
        if (event.key === next) target = (i + 1) % tabs.length;
        else if (event.key === prev) target = (i - 1 + tabs.length) % tabs.length;
        else if (event.key === "Home") target = 0;
        else if (event.key === "End") target = tabs.length - 1;
        if (target === null) return;
        event.preventDefault();
        select(target, true);
        tabs[target].focus();
      });
    });
    return select;
  }

  /* Hero demo: three phases of a watched page, events revealed one by one. */
  function initDemo() {
    const demo = document.querySelector("[data-demo]");
    const list = document.querySelector(".phases");
    if (!demo || !list) return;

    const tabs = Array.from(list.querySelectorAll('[role="tab"]'));
    const feeds = tabs.map((tab) => document.getElementById(tab.getAttribute("aria-controls")));
    const pill = demo.querySelector("[data-pill]");
    const pillText = demo.querySelector("[data-pill-text]");
    const toggle = demo.querySelector("[data-demo-toggle]");
    const labels = JSON.parse(demo.getAttribute("data-status-labels") || "{}");

    const STEP = 1250;
    const LEAD = 350;
    const HOLD = 3400;

    let phase = 0;
    let elapsed = 0;
    let last = 0;
    let frame = 0;
    let visible = false;
    let userPaused = false;

    const events = (i) => Array.from(feeds[i].children);
    const duration = (i) => LEAD + events(i).length * STEP + HOLD;

    function setStatus(status) {
      if (!status || !labels[status]) return;
      pill.setAttribute("data-status", status);
      pillText.textContent = labels[status];
    }

    function statusAt(i, count) {
      let status = "healthy";
      events(i)
        .slice(0, count)
        .forEach((ev) => {
          if (ev.dataset.status) status = ev.dataset.status;
        });
      return status;
    }

    function setProgress(value) {
      tabs.forEach((tab, i) => tab.style.setProperty("--p", i === phase ? String(value) : "0"));
    }

    function render() {
      const list = events(phase);
      const shown = Math.max(0, Math.min(list.length, Math.floor((elapsed - LEAD) / STEP) + 1));
      list.forEach((ev, i) => {
        const was = ev.classList.contains("is-in");
        ev.classList.toggle("is-in", i < shown);
        // Only the newest event animates; the rest just move up.
        ev.classList.toggle("is-old", was && i < shown);
      });
      setStatus(statusAt(phase, Math.max(shown, 1)));
      setProgress(Math.min(1, elapsed / duration(phase)));
    }

    function showWhole() {
      events(phase).forEach((ev) => ev.classList.add("is-in", "is-old"));
      setStatus(statusAt(phase, events(phase).length));
      setProgress(1);
    }

    const running = () => visible && !userPaused && !reduceMotion.matches && !document.hidden;

    function tick(now) {
      frame = 0;
      if (!running()) return;
      elapsed += Math.min(now - last, 100);
      last = now;
      if (elapsed >= duration(phase)) {
        phase = (phase + 1) % tabs.length;
        elapsed = 0;
        select(phase, false);
      }
      render();
      frame = requestAnimationFrame(tick);
    }

    function sync() {
      const live = running();
      demo.classList.toggle("demo-live", !reduceMotion.matches);
      root.classList.toggle("paused", userPaused || reduceMotion.matches);
      if (live && !frame) {
        last = performance.now();
        frame = requestAnimationFrame(tick);
      } else if (!live && frame) {
        cancelAnimationFrame(frame);
        frame = 0;
      }
      if (reduceMotion.matches) showWhole();
    }

    const select = tablist(list, (index, fromUser) => {
      phase = index;
      if (fromUser) {
        elapsed = 0;
        if (userPaused || reduceMotion.matches) {
          showWhole();
          return;
        }
      }
      render();
    });

    toggle.addEventListener("click", () => {
      userPaused = !userPaused;
      toggle.setAttribute("aria-pressed", String(userPaused));
      toggle.setAttribute("aria-label", toggle.dataset[userPaused ? "labelPlay" : "labelPause"]);
      if (userPaused) showWhole();
      else {
        elapsed = 0;
        render();
      }
      sync();
    });

    new IntersectionObserver(
      (entries) => {
        visible = entries.some((entry) => entry.isIntersecting);
        sync();
      },
      { threshold: 0.2 },
    ).observe(demo);
    document.addEventListener("visibilitychange", sync);
    reduceMotion.addEventListener("change", sync);

    demo.classList.add("demo-live");
    render();
    sync();
  }

  function initTabs() {
    document.querySelectorAll('.case-list[role="tablist"], .term-tabs[role="tablist"]').forEach((list) => {
      tablist(list);
    });
  }

  function initCopy() {
    document.querySelectorAll("[data-copy]").forEach((button) => {
      const label = button.querySelector("span");
      const original = label.textContent;
      let timer = 0;
      button.addEventListener("click", async () => {
        const panel = button.closest(".term").querySelector(".term-panel:not([hidden])");
        const text = panel ? panel.getAttribute("data-copy-text") : "";
        try {
          await navigator.clipboard.writeText(text);
        } catch {
          const area = document.createElement("textarea");
          area.value = text;
          area.setAttribute("readonly", "");
          area.style.position = "fixed";
          area.style.opacity = "0";
          document.body.append(area);
          area.select();
          document.execCommand("copy");
          area.remove();
        }
        button.classList.add("is-done");
        label.textContent = button.getAttribute("data-copied");
        clearTimeout(timer);
        timer = setTimeout(() => {
          button.classList.remove("is-done");
          label.textContent = original;
        }, 1800);
      });
    });
  }

  function initMenu() {
    const button = document.querySelector("[data-menu]");
    const links = document.getElementById("nav-links");
    if (!button || !links) return;
    const set = (open) => {
      button.setAttribute("aria-expanded", String(open));
      button.setAttribute("aria-label", button.dataset[open ? "close" : "open"]);
      links.classList.toggle("is-open", open);
    };
    button.addEventListener("click", () => set(button.getAttribute("aria-expanded") !== "true"));
    links.addEventListener("click", (event) => {
      if (event.target.closest("a")) set(false);
    });
    document.addEventListener("keydown", (event) => {
      if (event.key === "Escape" && button.getAttribute("aria-expanded") === "true") {
        set(false);
        button.focus();
      }
    });
    window.matchMedia("(min-width: 901px)").addEventListener("change", (mq) => {
      if (mq.matches) set(false);
    });
  }

  function initLanguage() {
    document.querySelectorAll(".lang-opt[data-lang]").forEach((link) => {
      link.addEventListener("click", () => {
        try {
          localStorage.setItem("farenai-lang", link.dataset.lang);
        } catch {
          /* storage may be blocked; the link still works */
        }
        if (location.hash) link.href = link.href.split("#")[0] + location.hash;
      });
    });
  }

  initDemo();
  initTabs();
  initCopy();
  initMenu();
  initLanguage();
})();
