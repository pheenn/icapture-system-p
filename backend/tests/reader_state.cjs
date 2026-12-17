// Exercise the dashboard's actual watermark logic with isolated browser storage.
const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const vm = require('node:vm');

const source = fs.readFileSync(path.resolve(__dirname, '../../frontend/js/dashboard.js'), 'utf8');
const declarations = source.slice(0, source.indexOf('function playAlertSound'));
const reader = source.slice(source.indexOf('async function loadViewedState'), source.indexOf('function initPageNavigation'));

async function browser(storage, scope, currentCode) {
    const context = vm.createContext({
        window: {
            addEventListener() {},
            iCaptureAuth: {
                ready: Promise.resolve({ reader_scope: scope }),
                fetch: async () => ({ ok: !!currentCode, json: async () => ({ data: { violation_code: currentCode } }) })
            }
        },
        localStorage: {getItem: key => storage.get(key), setItem: (key, value) => storage.set(key, value)},
        updateViolationNavBadge() {}
    });
    await vm.runInContext(declarations + reader + '\nviewedReady', context);
    return code => vm.runInContext(code, context);
}

(async () => {
    const local = new Map([['icapture.lastViewedViolationId', '9999']]);
    const first = await browser(local, 'A', 'original');
    assert.equal(first('lastViewedViolationId'), 0);
    first('latestViolationCode = "original"; markViolationsViewed(42)');
    assert.equal((await browser(local, 'A', 'original'))('lastViewedViolationId'), 42);
    assert.equal((await browser(local, 'B', 'original'))('lastViewedViolationId'), 0);
    assert.equal((await browser(local, 'A', null))('lastViewedViolationId'), 0);
    assert.equal((await browser(local, 'A', 'reused'))('lastViewedViolationId'), 0);
    assert.equal((await browser(new Map(), 'A', 'original'))('lastViewedViolationId'), 0);
    console.log('PASS reader isolation, restore to lower IDs and ID reuse');
})().catch(error => { console.error(error); process.exitCode = 1; });
