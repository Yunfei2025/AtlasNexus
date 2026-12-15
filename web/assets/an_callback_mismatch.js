/* Notify users when an open page no longer matches the server's callbacks. */
(function () {
    'use strict';
    const originalFetch = window.fetch;
    if (!originalFetch) return;
    window.fetch = function () {
        return originalFetch.apply(this, arguments).then(function (response) {
            if (response.headers.get('X-AtlasNexus-Callback-Mismatch') === '1' &&
                    !document.getElementById('an-callback-mismatch-notice')) {
                const notice = document.createElement('div');
                notice.id = 'an-callback-mismatch-notice';
                notice.setAttribute('role', 'alert');
                notice.style.cssText = 'position:fixed;top:12px;right:12px;z-index:2147483647;' +
                    'background:#fff3cd;color:#3b2b00;border:1px solid #d5ad42;border-radius:6px;' +
                    'padding:12px 16px;box-shadow:0 3px 12px #0004;font:14px sans-serif';
                notice.appendChild(document.createTextNode(
                    'Dashboard changed. Save any unsaved edits, then reload this page. '));
                const button = document.createElement('button');
                button.textContent = 'Reload';
                button.onclick = function () { window.location.reload(); };
                notice.appendChild(button);
                (document.body || document.documentElement).appendChild(notice);
            }
            return response;
        });
    };
}());