(function () {
  "use strict";

  var TRIGGERS = [
    { id: "view", label: "On view" },
    { id: "scroll", label: "Scroll" },
    { id: "pointer", label: "Pointer" },
    { id: "press", label: "Press" },
    { id: "drag", label: "Drag" },
    { id: "ambient", label: "Ambient" }
  ];

  var MOVES = [
    {
      "id": "blur-clear-rise",
      "trigger": "view",
      "name": "Blur-clear rise",
      "line": "Headline words rise and sharpen one by one",
      "instruction": "Animate the main headline word by word. Each word rises 12px while a 6px blur clears and opacity goes 0 to 1 over 560ms, 28ms stagger, cubic-bezier(0.22, 1, 0.36, 1), starting at 40% visible. Under prefers-reduced-motion, show the final state with no movement."
    },
    {
      "id": "block-rise",
      "trigger": "view",
      "name": "Block rise",
      "line": "Cards enter from their own height and fade in",
      "instruction": "When the primary cards reach 20% visible, each enters from 80% of its own height with opacity 0 to 1 over 600ms, 80ms stagger, cubic-bezier(0.22, 1, 0.36, 1), once only. Under prefers-reduced-motion, show the final state with no movement."
    },
    {
      "id": "popover-scale",
      "trigger": "view",
      "name": "Popover scale-in",
      "line": "Menus grow from 0.9, never from zero",
      "instruction": "Open popovers and menus by scaling from 0.9 to 1 with opacity 0 to 1 over 150ms, cubic-bezier(0.22, 1, 0.36, 1), from the trigger's edge. Close in 100ms with cubic-bezier(0.64, 0, 0.78, 0). Under prefers-reduced-motion, fade only, with no scale."
    },
    {
      "id": "count-up-readout",
      "trigger": "view",
      "name": "Count-up readout",
      "line": "Main value counts up in steady-width digits",
      "instruction": "Count the main value readout from 0 to its value over 1200ms, cubic-bezier(0.22, 1, 0.36, 1), at 40% visible, once. Use tabular numerals in a fixed-width box so layout never shifts. Under prefers-reduced-motion, show the final value at once."
    },
    {
      "id": "visible-loop",
      "trigger": "view",
      "name": "Visible-only loop",
      "line": "Looping motion starts only when seen",
      "instruction": "Start the hero image's looping motion at 40% visible. Pause it below 30% visible or when the tab is hidden, using IntersectionObserver and visibilitychange, and resume without a jump. Under prefers-reduced-motion, show one still frame."
    },
    {
      "id": "depth-layers",
      "trigger": "scroll",
      "name": "Layered depth",
      "line": "Four layers drift at different speeds",
      "instruction": "Split the background into four layers that translate with scroll at ratios 0.2, 0.4, 0.7 and 1.0, deepest slowest. Use requestAnimationFrame and transform only. Stop updating when off-screen. Under prefers-reduced-motion, keep all layers static."
    },
    {
      "id": "sticky-stage",
      "trigger": "scroll",
      "name": "Sticky stage",
      "line": "A pinned scene steps through captioned states",
      "instruction": "Pin the hero image in a sticky stage while scroll moves it through 4 states. Each state swaps its caption with a 300ms cross-fade, cubic-bezier(0.32, 0.72, 0, 1). Scrolling back reverses each state. Under prefers-reduced-motion, show the states stacked with no movement."
    },
    {
      "id": "path-draw",
      "trigger": "scroll",
      "name": "Scroll path draw",
      "line": "A line draws as you scroll",
      "instruction": "Draw a thin SVG path beside the section headings with stroke-dashoffset tied to scroll progress, not time, so scrolling back erases it. Use CSS scroll-driven animation with an IntersectionObserver fallback. Under prefers-reduced-motion, show the full path."
    },
    {
      "id": "header-condense",
      "trigger": "scroll",
      "name": "Condensing header",
      "line": "Header shrinks after 80px of scroll",
      "instruction": "After 80px of scroll, condense the header: height 80px to 56px, logo scale 1 to 0.85, soft shadow fading in, over 280ms with cubic-bezier(0.32, 0.72, 0, 1). Reverse it the same way at the top. Under prefers-reduced-motion, change instantly."
    },
    {
      "id": "progress-hairline",
      "trigger": "scroll",
      "name": "Progress hairline",
      "line": "A thin line tracks page progress",
      "instruction": "Add a 2px hairline fixed at the top in the accent color. Scale it from 0 to 100% along the x axis with page scroll progress, with no smoothing lag. Update it with requestAnimationFrame. Under prefers-reduced-motion, update it in steps of 10%."
    },
    {
      "id": "cursor-spotlight",
      "trigger": "pointer",
      "name": "Cursor spotlight",
      "line": "A soft light follows the cursor inside cards",
      "instruction": "Inside the primary cards, show a 240px radial highlight at 14% opacity that follows the pointer, set through CSS variables on pointermove. On leave, fade it out over 200ms with cubic-bezier(0.22, 1, 0.36, 1). Under prefers-reduced-motion, show a fixed soft highlight."
    },
    {
      "id": "pointer-tilt",
      "trigger": "pointer",
      "name": "Pointer tilt",
      "line": "Cards lean toward the pointer",
      "instruction": "Tilt the primary cards toward the pointer, clamped to 6deg on each axis, following with a 120ms lag. On leave, return to flat with the same 120ms lag and easing, cubic-bezier(0.22, 1, 0.36, 1), with no snap. Under prefers-reduced-motion, do not tilt."
    },
    {
      "id": "sliding-indicator",
      "trigger": "pointer",
      "name": "Sliding indicator",
      "line": "Tab underline glides with a spring",
      "instruction": "Slide the tab indicator to the hovered or focused tab with a no-bounce spring (stiffness 380, damping 34, about 280ms) and scale that label from 0.98 to 1. Return to the active tab on leave. Under prefers-reduced-motion, move the indicator instantly."
    },
    {
      "id": "magnetic-button",
      "trigger": "pointer",
      "name": "Magnetic button",
      "line": "The main button leans toward a near pointer",
      "instruction": "Within 24px of the main call-to-action, pull it toward the pointer by at most 6px, over 200ms with cubic-bezier(0.22, 1, 0.36, 1). On leave, return in 200ms with the same easing. Under prefers-reduced-motion, do not move it."
    },
    {
      "id": "hover-lift",
      "trigger": "pointer",
      "name": "Hover lift",
      "line": "Cards rise and the shadow deepens",
      "instruction": "On hover, lift the primary cards 4px and deepen the shadow over 250ms with cubic-bezier(0.22, 1, 0.36, 1). Color changes take 150ms. Leave takes the same 250ms and easing. Apply only on hover-capable devices. Under prefers-reduced-motion, change color and shadow only."
    },
    {
      "id": "press-sink",
      "trigger": "press",
      "name": "Press sink",
      "line": "Buttons shrink and the shadow tightens",
      "instruction": "On press, scale the main call-to-action to 0.97 and shrink its shadow in 100ms. On release or cancel, return in 180ms with cubic-bezier(0.22, 1, 0.36, 1). Keep it interruptible. Under prefers-reduced-motion, change the shadow only."
    },
    {
      "id": "ink-ripple",
      "trigger": "press",
      "name": "Ink ripple",
      "line": "A ripple spreads from the press point",
      "instruction": "On press, spread a circular ripple from the exact press point across the main call-to-action, scale 0 to 1 and opacity 0.25 to 0 over 500ms, cubic-bezier(0.22, 1, 0.36, 1). Clip it to the button and remove it afterward. Under prefers-reduced-motion, use a 150ms color change only."
    },
    {
      "id": "overshoot-toggle",
      "trigger": "press",
      "name": "Overshoot toggle",
      "line": "Switches overshoot, then settle",
      "instruction": "Animate toggles so the knob overshoots its end by 3px, then settles in 320ms with cubic-bezier(0.32, 0.72, 0, 1). A rotary knob turns 14deg, then -2deg, then 0. A second click mid-move reverses from the current position. Under prefers-reduced-motion, switch instantly."
    },
    {
      "id": "consequence-chain",
      "trigger": "press",
      "name": "Consequence chain",
      "line": "One click sets off staged reactions",
      "instruction": "On click of the main call-to-action, run 3 staged reactions over 1.2s. The button presses in at 0ms for 120ms, a result card rises from 80% of its height at 300ms, and the main value readout flashes at 700ms. A second click skips to the end. Under prefers-reduced-motion, show the result with no movement."
    },
    {
      "id": "quiet-tick",
      "trigger": "press",
      "name": "Quiet tick",
      "line": "A faint tick sound on press",
      "instruction": "Play a 20ms tick from an audio oscillator at 0.18 gain on press. Start audio only after the first user gesture and allow at most one tick per 30ms. Add a visible mute control. Under prefers-reduced-motion, keep the sound and limit visual feedback to a color change."
    },
    {
      "id": "precision-drag",
      "trigger": "drag",
      "name": "Precision drag",
      "line": "200px of drag covers the full range",
      "instruction": "Map 200px of horizontal drag on the main slider to its full range, with pointer capture so a release outside still ends the drag. Holding Shift gives 10x finer control and can toggle mid-drag without a jump. Alt-click resets. Under prefers-reduced-motion, apply values with no easing."
    },
    {
      "id": "detent-snap",
      "trigger": "drag",
      "name": "Detent snap",
      "line": "Value clicks into place near key stops",
      "instruction": "Snap the main slider to each marked stop when within 1% of travel. Settle in 120ms with cubic-bezier(0.22, 1, 0.36, 1), set a data-snapped attribute and highlight the tick mark. Leaving the zone releases it smoothly. Under prefers-reduced-motion, snap with no easing."
    },
    {
      "id": "stretch-wobble",
      "trigger": "drag",
      "name": "Stretch and wobble",
      "line": "Pulled item stretches, then wobbles back",
      "instruction": "While dragging the primary cards, stretch the dragged card up to 8% along the drag, resisting more with distance. On release, return with 3 damped oscillations over 600ms, each about half the last. A new drag interrupts it. Under prefers-reduced-motion, return directly with no oscillation."
    },
    {
      "id": "drag-reorder",
      "trigger": "drag",
      "name": "Drag to reorder",
      "line": "Neighbors slide aside as you drag",
      "instruction": "Let the primary cards be reordered by dragging with pointer capture. The dragged card lifts with a larger shadow, neighbors slide to new slots in 220ms with cubic-bezier(0.32, 0.72, 0, 1), and it settles in 200ms on release. Escape cancels. Under prefers-reduced-motion, move items instantly."
    },
    {
      "id": "editable-readout",
      "trigger": "drag",
      "name": "Editable readout",
      "line": "Fixed-width value edits on double-click",
      "instruction": "Show the main value readout in a fixed-width box with tabular numerals, updating live while dragging. Double-click turns it into an input. Enter applies, Escape cancels, and the value clamps to range. Under prefers-reduced-motion, update the number with no movement."
    },
    {
      "id": "grain-bloom",
      "trigger": "ambient",
      "name": "Grain over bloom",
      "line": "Film grain drifts over a slow glow",
      "instruction": "Place Canvas 2D film grain at 6% opacity over a radial bloom behind the content. Drift the grain and breathe the bloom in a seamless 10s loop painted at 30fps. Pause off-screen and when the tab is hidden. Under prefers-reduced-motion, show one still frame."
    },
    {
      "id": "border-trail",
      "trigger": "ambient",
      "name": "Orbiting border trail",
      "line": "A light arc circles the card border",
      "instruction": "Orbit a conic-gradient trail covering 12% of the border of the primary cards once every 10s, linear, using a registered angle property or a rotating mask. Pause off-screen and when the tab is hidden. Under prefers-reduced-motion, show a static trail."
    },
    {
      "id": "live-pulse",
      "trigger": "ambient",
      "name": "Live pulse",
      "line": "Status dot breathes, only when live",
      "instruction": "Pulse the live-status indicator's opacity from 1 to 0.5 and back over 2s with ease-in-out, only while the state is live. Stop when it is not live, when off-screen, or when the tab is hidden. Under prefers-reduced-motion, show it steady at full opacity."
    },
    {
      "id": "level-meter",
      "trigger": "ambient",
      "name": "Level meter",
      "line": "Bars fall steadily and hold a peak",
      "instruction": "Build a 24-segment level meter beside the main value readout. It rises in 15ms and falls at a constant rate. A peak tick holds 1.2s, then falls over 600ms. Paint only while on-screen. Under prefers-reduced-motion, repaint every 250ms with no easing."
    },
    {
      "id": "light-shift",
      "trigger": "ambient",
      "name": "Slow light shift",
      "line": "Background light drifts over a minute",
      "instruction": "Shift the background light through 3 tones over 60s as a slow gradient drift, ease-in-out between tones, looping seamlessly. Pause off-screen and when the tab is hidden. Under prefers-reduced-motion, show one fixed tone."
    }
  ];

  var FULL_TEXT = "The edit is full. Shorten it to add this move.";
  var root = null;
  var list = null;
  var statusEl = null;
  var textarea = null;
  var active = TRIGGERS[0].id;

  function el(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined) node.textContent = text;
    return node;
  }

  function setStatus(text) {
    if (statusEl) statusEl.textContent = text;
  }

  function syncDisabled() {
    if (!list) return;
    var off = !textarea || textarea.disabled;
    list.querySelectorAll(".craft-move").forEach(function (button) {
      button.disabled = off;
    });
  }

  function insert(move, button) {
    if (!textarea || textarea.disabled) return;
    var base = textarea.value.trimEnd();
    var next = base ? base + "\n" + move.instruction : move.instruction;
    var limit = textarea.maxLength;
    if (limit > 0 && next.length > limit) {
      setStatus(FULL_TEXT);
      return;
    }
    textarea.value = next;
    textarea.dispatchEvent(new Event("input", { bubbles: true }));
    textarea.focus();
    textarea.setSelectionRange(next.length, next.length);
    button.classList.add("is-added");
    setTimeout(function () {
      button.classList.remove("is-added");
    }, 1200);
    setStatus("Added: " + move.name + ".");
  }

  function renderList() {
    var items = MOVES.filter(function (move) {
      return move.trigger === active;
    }).map(function (move) {
      var item = el("li");
      var button = el("button", "craft-move");
      button.type = "button";
      button.dataset.move = move.id;
      button.appendChild(el("b", "", move.name));
      button.appendChild(el("small", "", move.line));
      button.addEventListener("click", function () {
        insert(move, button);
      });
      item.appendChild(button);
      return item;
    });
    list.replaceChildren.apply(list, items);
    syncDisabled();
  }

  function select(id, focus) {
    active = id;
    root.querySelectorAll(".craft-trigger").forEach(function (tab) {
      var on = tab.dataset.trigger === id;
      tab.setAttribute("aria-selected", on ? "true" : "false");
      tab.tabIndex = on ? 0 : -1;
      if (on && focus) tab.focus();
    });
    renderList();
  }

  function onTabKey(event) {
    var step = event.key === "ArrowRight" ? 1 : event.key === "ArrowLeft" ? -1 : 0;
    if (!step) return;
    event.preventDefault();
    var index = TRIGGERS.findIndex(function (t) {
      return t.id === active;
    });
    var next = (index + step + TRIGGERS.length) % TRIGGERS.length;
    select(TRIGGERS[next].id, true);
  }

  function init() {
    root = document.getElementById("craft-moves");
    textarea = document.getElementById("refine-instruction");
    if (!root || root.dataset.craftReady) return;
    root.dataset.craftReady = "1";

    var title = el("h3", "craft-title", "Motion moves");
    title.id = "craft-moves-title";
    var intro = el(
      "p",
      "craft-intro",
      "Pick a trigger, then a move. It is added to your edit as a precise instruction you can change."
    );
    var tabs = el("div", "craft-triggers");
    tabs.setAttribute("role", "tablist");
    tabs.setAttribute("aria-label", "Motion trigger");
    tabs.setAttribute("data-segmented", "");
    TRIGGERS.forEach(function (trigger, index) {
      var tab = el("button", "craft-trigger", trigger.label);
      tab.type = "button";
      tab.setAttribute("role", "tab");
      tab.setAttribute("aria-selected", index === 0 ? "true" : "false");
      tab.setAttribute("aria-controls", "craft-move-list");
      tab.tabIndex = index === 0 ? 0 : -1;
      tab.dataset.trigger = trigger.id;
      tab.addEventListener("click", function () {
        select(trigger.id, false);
      });
      tab.addEventListener("keydown", onTabKey);
      tabs.appendChild(tab);
    });
    list = el("ul", "craft-list");
    list.id = "craft-move-list";
    list.setAttribute("role", "tabpanel");
    statusEl = el("p", "craft-status");
    statusEl.setAttribute("role", "status");

    root.replaceChildren(title, intro, tabs, list, statusEl);
    renderList();

    if (textarea) {
      new MutationObserver(syncDisabled).observe(textarea, {
        attributes: true,
        attributeFilter: ["disabled"]
      });
    }
  }

  if (document.readyState === "loading") {
    document.addEventListener("DOMContentLoaded", init);
  } else {
    init();
  }
})();
