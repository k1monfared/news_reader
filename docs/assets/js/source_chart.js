// Related stories by source: one chart with three views (per-source small
// multiples on a shared scale, stacked counts, 100% stacked share), source
// checkboxes, zoom, and drag-to-pan. Data is embedded by the Sources page in
// #source-history as {dates: [...], sources: [{name, related: [...], total}]}.
// A null value means no recorded run for that source on that day.
(function () {
  "use strict";
  var dataEl = document.getElementById("source-history");
  var root = document.getElementById("source-chart");
  if (!dataEl || !root) return;

  var data;
  try {
    data = JSON.parse(dataEl.textContent);
  } catch (e) {
    return;
  }
  if (!data || !data.dates || !data.dates.length || !data.sources) return;

  var dates = data.dates;
  var sources = data.sources;
  var PALETTE = [
    "#4e79a7", "#f28e2b", "#e15759", "#76b7b2", "#59a14f",
    "#edc948", "#b07aa1", "#ff9da7", "#9c755f", "#bab0ac"
  ];
  sources.forEach(function (s, i) { s.color = PALETTE[i % PALETTE.length]; });

  var MIN_W = 4;
  var MAX_W = 48;
  var DEFAULT_W = 14;
  var ROW_H = 56;
  var BIG_H = 220;

  var state = {
    mode: "multiples",
    barW: DEFAULT_W,
    selected: sources.map(function () { return true; })
  };

  var plot = root.querySelector(".src-plot");
  var boxes = root.querySelector(".src-boxes");
  var tipEl = root.querySelector(".chart-tip");
  var scroll = null;

  // ---- Source checkboxes ----
  sources.forEach(function (s, i) {
    var label = document.createElement("label");
    label.className = "src-box";
    var cb = document.createElement("input");
    cb.type = "checkbox";
    cb.checked = true;
    cb.addEventListener("change", function () {
      state.selected[i] = cb.checked;
      rerender();
    });
    var sw = document.createElement("span");
    sw.className = "src-swatch";
    sw.style.backgroundColor = s.color;
    label.appendChild(cb);
    label.appendChild(sw);
    label.appendChild(document.createTextNode(s.name));
    boxes.appendChild(label);
  });

  function setAll(on) {
    state.selected = sources.map(function () { return on; });
    Array.prototype.forEach.call(boxes.querySelectorAll("input"), function (cb) {
      cb.checked = on;
    });
    rerender();
  }
  root.querySelector('[data-pick="all"]').addEventListener("click", function () { setAll(true); });
  root.querySelector('[data-pick="none"]').addEventListener("click", function () { setAll(false); });

  // ---- Mode buttons ----
  var modeBtns = root.querySelectorAll("[data-mode]");
  Array.prototype.forEach.call(modeBtns, function (btn) {
    btn.addEventListener("click", function () {
      state.mode = btn.getAttribute("data-mode");
      Array.prototype.forEach.call(modeBtns, function (b) {
        b.setAttribute("aria-pressed", b === btn ? "true" : "false");
      });
      rerender();
    });
  });

  // ---- Tooltip ----
  function showTip(e, text) {
    tipEl.textContent = text;
    tipEl.hidden = false;
    var rect = root.getBoundingClientRect();
    tipEl.style.left = e.clientX - rect.left + "px";
    tipEl.style.top = e.clientY - rect.top - 10 + "px";
  }
  function hideTip() { tipEl.hidden = true; }
  function bindTip(el, text) {
    el.addEventListener("mouseenter", function (e) { showTip(e, text); });
    el.addEventListener("mousemove", function (e) { showTip(e, text); });
    el.addEventListener("mouseleave", hideTip);
  }

  // ---- Helpers ----
  function selectedSources() {
    return sources.filter(function (s, i) { return state.selected[i]; });
  }
  function dayHasRun(sel, d) {
    return sel.some(function (s) { return s.related[d] !== null && s.related[d] !== undefined; });
  }
  function val(s, d) {
    var v = s.related[d];
    return v === null || v === undefined ? 0 : v;
  }
  function pct(part, whole) {
    return whole > 0 ? Math.round((part / whole) * 100) : 0;
  }
  function el(tag, cls) {
    var n = document.createElement(tag);
    if (cls) n.className = cls;
    return n;
  }

  function axisCell(height, top, mid, label, color) {
    var cell = el("div", "src-axis-cell");
    cell.style.height = height + "px";
    if (label) {
      var name = el("span", "src-axis-name");
      if (color) {
        var sw = el("span", "src-swatch");
        sw.style.backgroundColor = color;
        name.appendChild(sw);
      }
      name.appendChild(document.createTextNode(label));
      cell.appendChild(name);
    }
    var ticks = el("span", "src-axis-ticks");
    [top, mid, "0"].forEach(function (t) {
      var s = el("span");
      s.textContent = t === null ? "" : t;
      ticks.appendChild(s);
    });
    cell.appendChild(ticks);
    return cell;
  }

  function xAxis() {
    var axis = el("div", "chart-x");
    dates.forEach(function (date, d) {
      var label = el("span", "x-label");
      label.style.width = state.barW + "px";
      if (d % 7 === 0 || d === dates.length - 1) label.textContent = date.slice(5);
      axis.appendChild(label);
    });
    return axis;
  }

  // One strip of day columns. segmentsFor(d) returns [{h: percent, color}]
  // bottom to top, or null for a day with no run.
  function strip(height, segmentsFor, tipFor) {
    var row = el("div", "bars src-row");
    row.style.height = height + "px";
    dates.forEach(function (date, d) {
      var col = el("div", "bar-col src-col");
      col.style.width = state.barW + "px";
      var segs = segmentsFor(d);
      if (segs === null) {
        col.classList.add("src-gap");
      } else {
        segs.forEach(function (seg) {
          if (seg.h <= 0) return;
          var b = el("div", "src-seg");
          b.style.height = seg.h + "%";
          b.style.backgroundColor = seg.color;
          col.appendChild(b);
        });
      }
      bindTip(col, tipFor(d));
      row.appendChild(col);
    });
    return row;
  }

  function stackTip(sel, d, asShare) {
    if (!dayHasRun(sel, d)) return dates[d] + ": no run";
    var total = 0;
    sel.forEach(function (s) { total += val(s, d); });
    var lines = [dates[d] + ": " + total + " related"];
    sel.slice()
      .sort(function (a, b) { return val(b, d) - val(a, d); })
      .forEach(function (s) {
        var v = val(s, d);
        lines.push(s.name + ": " + (asShare ? pct(v, total) + "% (" + v + ")" : v));
      });
    return lines.join("\n");
  }

  // ---- Render ----
  function render() {
    plot.innerHTML = "";
    hideTip();
    var sel = selectedSources();
    if (!sel.length) {
      var empty = el("p", "chart-note");
      empty.textContent = "No sources selected.";
      plot.appendChild(empty);
      scroll = null;
      return;
    }

    var axis = el("div", "src-axis");
    scroll = el("div", "chart-scroll src-scroll");
    var rows = el("div", "src-rows");

    if (state.mode === "multiples") {
      var max = 0;
      sel.forEach(function (s) {
        s.related.forEach(function (v) { if (v !== null && v > max) max = v; });
      });
      if (max <= 0) max = 1;
      sel.forEach(function (s) {
        axis.appendChild(axisCell(ROW_H, String(max), null, s.name, s.color));
        rows.appendChild(strip(
          ROW_H,
          function (d) {
            var v = s.related[d];
            if (v === null || v === undefined) return null;
            return [{ h: (v / max) * 100, color: s.color }];
          },
          function (d) {
            var v = s.related[d];
            if (v !== null && v !== undefined) return dates[d] + ", " + s.name + ": " + v;
            var ran = sources.some(function (o) { return o.related[d] !== null && o.related[d] !== undefined; });
            return dates[d] + ", " + s.name + ": " + (ran ? "not recorded" : "no run");
          }
        ));
      });
    } else {
      var share = state.mode === "share";
      var top = 0;
      if (!share) {
        dates.forEach(function (_, d) {
          var t = 0;
          sel.forEach(function (s) { t += val(s, d); });
          if (t > top) top = t;
        });
        if (top <= 0) top = 1;
      }
      axis.appendChild(axisCell(
        BIG_H,
        share ? "100%" : String(top),
        share ? "50%" : String(Math.floor(top / 2)),
        null,
        null
      ));
      rows.appendChild(strip(
        BIG_H,
        function (d) {
          if (!dayHasRun(sel, d)) return null;
          var total = 0;
          sel.forEach(function (s) { total += val(s, d); });
          var denom = share ? total : top;
          if (denom <= 0) return [];
          return sel.map(function (s) {
            return { h: (val(s, d) / denom) * 100, color: s.color };
          });
        },
        function (d) { return stackTip(sel, d, share); }
      ));
    }

    rows.appendChild(xAxis());
    scroll.appendChild(rows);
    plot.appendChild(axis);
    plot.appendChild(scroll);
    bindPan(scroll);
  }

  function rerender() {
    var left = scroll ? scroll.scrollLeft : null;
    var atEnd = scroll ? scroll.scrollLeft + scroll.clientWidth >= scroll.scrollWidth - 2 : true;
    render();
    if (!scroll) return;
    scroll.scrollLeft = atEnd || left === null ? scroll.scrollWidth : left;
  }

  // ---- Zoom and pan ----
  function zoom(factor) {
    if (!scroll) return;
    var ratio = scroll.scrollWidth
      ? (scroll.scrollLeft + scroll.clientWidth / 2) / scroll.scrollWidth
      : 1;
    state.barW = Math.max(MIN_W, Math.min(MAX_W, Math.round(state.barW * factor)));
    render();
    scroll.scrollLeft = ratio * scroll.scrollWidth - scroll.clientWidth / 2;
  }
  root.querySelector('[data-zoom="in"]').addEventListener("click", function () { zoom(1.4); });
  root.querySelector('[data-zoom="out"]').addEventListener("click", function () { zoom(1 / 1.4); });
  root.querySelector('[data-zoom="reset"]').addEventListener("click", function () {
    state.barW = DEFAULT_W;
    render();
    if (scroll) scroll.scrollLeft = scroll.scrollWidth;
  });

  var drag = null;
  function bindPan(sc) {
    sc.addEventListener("mousedown", function (e) {
      drag = { x: e.pageX, left: sc.scrollLeft, el: sc };
      sc.classList.add("dragging");
      e.preventDefault();
    });
    sc.addEventListener(
      "wheel",
      function (e) {
        if (e.ctrlKey || e.metaKey) {
          e.preventDefault();
          zoom(e.deltaY < 0 ? 1.15 : 1 / 1.15);
        }
      },
      { passive: false }
    );
  }
  window.addEventListener("mousemove", function (e) {
    if (drag) drag.el.scrollLeft = drag.left - (e.pageX - drag.x);
  });
  window.addEventListener("mouseup", function () {
    if (drag) drag.el.classList.remove("dragging");
    drag = null;
  });

  render();
  if (scroll) scroll.scrollLeft = scroll.scrollWidth;
})();
