/* AtlasNexus — right-align numeric table columns.
 *
 * Finds every DataTable and plain HTML table in the app and, per column,
 * checks whether most non-empty cells read as numbers (e.g. 1.43, -0.62,
 * +5.50%, 3.9x, 29,581 MM, 2.31bp). Those columns get the class "an-num"
 * on their cells and header; design.css right-aligns .an-num.
 *
 * It only reads text and toggles one class. Values, formats and colors are
 * not touched. Date pickers / calendars are skipped.
 */
(function () {
  "use strict";

  // Number with optional sign, thousands separators, decimals and a short unit.
  // Tenor labels (1Y, 3M) are deliberately not numbers: they stay left as labels.
  var NUM_RE = /^[+\-−]?\(?[\d][\d, \s]*(\.\d+)?\)?\s*(%|bp|bps|x|×|mm|MM|k|K|bn|σ)?$/;
  var EMPTY_RE = /^(|-|—|–|n\/a|N\/A|nan|NaN|None)$/;
  var SKIP_SEL = "[class*='datepicker'], [class*='DayPicker'], [class*='Calendar'], [class*='calendar']";
  var THRESHOLD = 0.8;

  function isNumeric(text) {
    return NUM_RE.test(text);
  }
  function isEmpty(text) {
    return EMPTY_RE.test(text);
  }

  function decide(cellsByCol) {
    var numericCols = {};
    Object.keys(cellsByCol).forEach(function (key) {
      var cells = cellsByCol[key];
      var filled = 0, num = 0;
      for (var i = 0; i < cells.length; i++) {
        var t = (cells[i].textContent || "").trim();
        if (isEmpty(t)) continue;
        filled++;
        if (isNumeric(t)) num++;
      }
      numericCols[key] = filled > 0 && num / filled >= THRESHOLD;
    });
    return numericCols;
  }

  function toggle(el, on) {
    if (on) { if (!el.classList.contains("an-num")) el.classList.add("an-num"); }
    else if (el.classList.contains("an-num")) el.classList.remove("an-num");
  }

  // Dash DataTable: cells carry data-dash-column.
  function alignDataTable(container) {
    var cells = container.querySelectorAll("td.dash-cell[data-dash-column]");
    var byCol = {};
    for (var i = 0; i < cells.length; i++) {
      var c = cells[i].getAttribute("data-dash-column");
      (byCol[c] = byCol[c] || []).push(cells[i]);
    }
    var numeric = decide(byCol);
    Object.keys(byCol).forEach(function (c) {
      byCol[c].forEach(function (td) { toggle(td, numeric[c]); });
    });
    var heads = container.querySelectorAll("th.dash-header[data-dash-column]");
    for (var j = 0; j < heads.length; j++) {
      toggle(heads[j], !!numeric[heads[j].getAttribute("data-dash-column")]);
    }
  }

  // Plain html.Table: columns by cell index (rows with colspan are skipped).
  function alignHtmlTable(table) {
    if (table.closest(SKIP_SEL) || table.closest(".dash-table-container")) return;
    var rows = table.querySelectorAll("tbody tr, :scope > tr");
    var byCol = {};
    for (var i = 0; i < rows.length; i++) {
      var tds = rows[i].children;
      var spans = false;
      for (var k = 0; k < tds.length; k++) if (tds[k].colSpan > 1) { spans = true; break; }
      if (spans) continue;
      for (var j = 0; j < tds.length; j++) {
        if (tds[j].tagName !== "TD") continue;
        (byCol[j] = byCol[j] || []).push(tds[j]);
      }
    }
    var numeric = decide(byCol);
    Object.keys(byCol).forEach(function (c) {
      byCol[c].forEach(function (td) { toggle(td, numeric[c]); });
    });
    var headRow = table.querySelector("thead tr");
    if (!headRow) {
      var first = table.querySelector("tr");
      if (first && first.querySelector("th") && !first.querySelector("td")) headRow = first;
    }
    if (headRow) {
      var ths = headRow.children;
      var spanned = false;
      for (var h = 0; h < ths.length; h++) if (ths[h].colSpan > 1) spanned = true;
      if (!spanned) for (var m = 0; m < ths.length; m++) toggle(ths[m], !!numeric[m]);
    }
  }

  function run() {
    var dts = document.querySelectorAll(".dash-table-container");
    for (var i = 0; i < dts.length; i++) alignDataTable(dts[i]);
    var tables = document.querySelectorAll(".app__container table");
    for (var j = 0; j < tables.length; j++) alignHtmlTable(tables[j]);
  }

  var pending = false;
  function schedule() {
    if (pending) return;
    pending = true;
    window.requestAnimationFrame(function () {
      pending = false;
      try { run(); } catch (e) { /* never break the page over alignment */ }
    });
  }

  function start() {
    schedule();
    // Only childList/characterData: our own class toggles don't re-trigger.
    new MutationObserver(schedule).observe(document.body, {
      childList: true, subtree: true, characterData: true
    });
  }

  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
