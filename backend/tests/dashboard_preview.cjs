// Optional Playwright probe. The preview comes from the real benchmark worker.
// Only the isolated test server receives the short-lived access token.
const { chromium } = require('playwright-core');
const path = require('node:path');
const fs = require('node:fs');
const assert = require('node:assert/strict');

(async () => {
    const { port, token, duration } = JSON.parse(fs.readFileSync(0, 'utf8'));
    const origin = 'http://127.0.0.1:' + port;
    const frontend = path.resolve(__dirname, '../../frontend');
    const browser = await chromium.launch({ executablePath: process.env.CHROME_PATH, headless: true });
    try {
        const page = await browser.newPage({ viewport: { width: 1440, height: 900 } });
        const errors = [];
        let plateOnline = false;
        let healthRequests = 0;
        let simulatedStall = false;
        page.on('pageerror', e => errors.push(e.name));
        await page.route('**/*', async route => {
            const url = new URL(route.request().url());
            if (url.origin !== origin) return route.abort();
            const name = url.pathname;
            if (name === '/api/health') {
                healthRequests++;
                if (simulatedStall) return route.fulfill({json:{
                    detection:{state:'degraded', ready:false, models_ready:true, message:'Camera input stalled.'},
                    camera:{cameras:{'bench-0':{
                        online:true, state:'stalled', capture_fps:0, preview_fps:2,
                        preview_source_fps:0, frame_age_seconds:2, ai_state:'input_stalled'
                    }}}
                }});
            }
            if (name === '/api/cameras/bench-0/preview' || name === '/api/health') {
                return route.continue({ headers: { ...route.request().headers(), Authorization: token } });
            }
            if (name === '/api/admin/check-session') return route.fulfill({json: {authenticated:true}});
            if (name === '/api/cameras/pairs') return route.fulfill({json: {success:true, data:[{
                pair_id:'sample', pair_name:'Recorded road', location:'Local', direction:'eastbound',
                main_camera:{camera_name:'Main', camera_id:'bench-0', active_status:1, online:true},
                plate_camera:{camera_name:'Plate', camera_id:'plate', active_status:1, online:plateOnline}
            }]}});
            if (name === '/api/dashboard/stats') return route.fulfill({json:{success:true, data:{pending_count:0}}});
            if (name.startsWith('/api/')) return route.fulfill({json:{success:true, data:[]}});
            if (/^\/(css|img|js)\/[\w.-]+$/.test(name) || name === '/') {
                return route.fulfill({path:path.join(frontend, name === '/' ? 'index.html' : name)});
            }
            return route.abort();
        });
        await page.goto(origin, {waitUntil:'domcontentloaded'});
        await page.waitForFunction(() => document.querySelector('.camera-stream')?.naturalWidth > 0,
                                   null, {timeout:15000});
        await page.waitForFunction(() => document.querySelector('#detectionState').textContent.includes('capture'),
                                   null, {timeout:10000});
        const main = await page.locator('.camera-stream').first().elementHandle();
        const measurement = await page.evaluate(async seconds => {
            const img = document.querySelector('.camera-stream');
            const canvas = document.createElement('canvas');
            canvas.width = 16;
            canvas.height = 9;
            const ctx = canvas.getContext('2d', {willReadFrequently:true});
            let previous, changes = 0, polls = 0;
            const start = performance.now();
            while ((performance.now() - start) / 1000 < seconds) {
                await new Promise(resolve => requestAnimationFrame(resolve));
                ctx.drawImage(img, 0, 0, 16, 9);
                const pixels = ctx.getImageData(0, 0, 16, 9).data;
                if (previous && previous.some((value, i) => value !== pixels[i])) changes++;
                previous = pixels;
                polls++;
            }
            return { distinct_image_changes: changes, polls, width:img.naturalWidth, height:img.naturalHeight,
                     observed_changes_per_second: changes / ((performance.now() - start) / 1000) };
        }, duration);
        assert(healthRequests >= Math.max(2, Math.floor(duration / 2)), 'live health polling stopped');
        simulatedStall = true;
        await page.waitForFunction(() => {
            const text = document.querySelector('#detectionState').textContent;
            return text.includes('preview 0 fps') && text.includes('last frame 2 s ago') &&
                document.querySelector('.camera-card .live-badge').textContent.includes('STALLED');
        }, null, {timeout:5000});
        simulatedStall = false;
        await page.waitForFunction(() => document.querySelector('.camera-card .live-badge')
            .textContent.includes('ONLINE'), null, {timeout:5000});
        assert(await main.evaluate(img => img.isConnected), 'brief stall replaced a connected stream');
        plateOnline = true;
        await page.evaluate(() => loadDashboardCameras());
        assert(await main.evaluate(img => img.isConnected), 'unrelated camera replaced the main stream');
        await page.setViewportSize({width:390, height:844});
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(resolve)));
        const overflow = await page.evaluate(() => document.documentElement.scrollWidth - innerWidth);
        assert.equal(await page.locator('#mainCameraProtocol option').count(), 2);
        assert.equal(await page.locator('#plateCameraProtocol option').count(), 2);
        console.log(JSON.stringify({...measurement, mobile_overflow_px:overflow, errors}));
    } finally {
        await browser.close();
    }
})().catch(e => { console.error(e.message); process.exitCode = 1; });
