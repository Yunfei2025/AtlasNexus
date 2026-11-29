/* AtlasNexus — typographic numbers on screen, plain numbers on copy.
 *
 * Display only: in visible text, a hyphen-minus that starts a number becomes
 * a true minus (U+2212) and thousands commas become no-break spaces (U+00A0),
 * e.g. "-1,640.9" shows as "-1 640.9" with a true minus. (A thin space U+2009
 * was too narrow to see in IBM Plex Sans; U+00A0 is visible and never wraps.)
 * Data, inputs, DataTable sorting and DataTable copy are untouched (they use
 * the underlying values).
 *
 * Copy/paste safety: text copied from the page is converted back to a plain
 * "-" and "," (only a no-break space between digit groups becomes a comma),
 * so pasting into a trading app or Excel still parses.
 *
 * Skipped: inputs/textareas, <pre>/<code> (logs), <svg> (Plotly already uses
 * a true minus), scripts/styles, dropdown internals and date pickers.
 */
(function () {
  "use strict";
  var MINUS = "−", GROUP = " ";
  // "-" at start or after space ( [ = / ~ : (not after a letter/digit) and before a digit
  var MINUS_RE = /(^|[\s(\[=/~:])-(?=\d)/g;
  // "," between a digit and exactly three digits (thousands grouping)
  var THOUSANDS_RE = /(\d),(?=\d{3}(?!\d))/g;
  // reverse, for copy
  var GROUP_BACK_RE = /(\d) (?=\d{3}(?!\d))/g;
  var SKIP_TAGS = { INPUT: 1, TEXTAREA: 1, SCRIPT: 1, STYLE: 1, PRE: 1, CODE: 1, svg: 1, SVG: 1, OPTION: 1 };
  var SKIP_SEL = "svg, pre, code, input, textarea, [contenteditable], .dash-dropdown, " +
                 "[class*='datepicker'], [class*='DayPicker'], .rc-log-viewer";

  function convert(text) {
    if (text.indexOf("-") < 0 && text.indexOf(",") < 0) return text;
    return text.replace(MINUS_RE, "$1" + MINUS).replace(THOUSANDS_RE, "$1" + GROUP);
  }

  function fixTextNode(node) {
    var p = node.parentNode;
    if (!p || p.nodeType !== 1 || SKIP_TAGS[p.tagName]) return;
    if (p.closest && p.closest(SKIP_SEL)) return;
    var v = node.nodeValue, c = convert(v);
    if (c !== v) node.nodeValue = c;   // same node: React keeps its reference
  }

  function walk(root) {
    if (!root) return;
    if (root.nodeType === 3) { fixTextNode(root); return; }
    if (root.nodeType !== 1 || SKIP_TAGS[root.tagName]) return;
    if (root.closest && root.closest(SKIP_SEL)) return;
    var tw = document.createTreeWalker(root, NodeFilter.SHOW_TEXT, null);
    var n;
    while ((n = tw.nextNode())) fixTextNode(n);
  }

  var queue = [], scheduled = false;
  function flush() {
    scheduled = false;
    var items = queue; queue = [];
    for (var i = 0; i < items.length; i++) {
      try { walk(items[i]); } catch (e) { /* never break the page over typography */ }
    }
  }
  function enqueue(node) {
    queue.push(node);
    if (!scheduled) { scheduled = true; window.requestAnimationFrame(flush); }
  }

  // Copy: hand other apps plain ASCII numbers.
  document.addEventListener("copy", function (e) {
    var sel = window.getSelection && window.getSelection();
    if (!sel || sel.isCollapsed || !e.clipboardData) return;
    var text = sel.toString();
    var plain = text.split(MINUS).join("-").replace(GROUP_BACK_RE, "$1,");
    if (plain === text) return;
    e.clipboardData.setData("text/plain", plain);
    e.preventDefault();
  });

  function start() {
    enqueue(document.body);
    new MutationObserver(function (records) {
      for (var i = 0; i < records.length; i++) {
        var r = records[i];
        if (r.type === "characterData") enqueue(r.target);
        else for (var j = 0; j < r.addedNodes.length; j++) enqueue(r.addedNodes[j]);
      }
    }).observe(document.body, { childList: true, subtree: true, characterData: true });
  }
  if (document.readyState === "loading") document.addEventListener("DOMContentLoaded", start);
  else start();
})();
