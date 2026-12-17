// Optional, self-contained dashboard regression probe. No access to a live service or browser profile.
const { chromium } = require('playwright-core');
const assert = require('node:assert/strict');
const path = require('node:path');
const fs = require('node:fs');
const web = path.resolve(__dirname, '../../frontend');
const origin = 'http://127.0.0.1:39874';
const base = '/api/footage-tests';
(async () => {
    const browser = await chromium.launch({headless:true, executablePath:process.env.CHROME_PATH});
    try {
        const page = await browser.newPage({viewport:{width:1360,height:840}});
        const errors = [];
        page.on('pageerror', e => errors.push(e.message));
        page.setDefaultTimeout(6000);
        let selection = {version:'default', name:'road.mp4', available:true, default_available:true};
        const dual = {helmet:{available:false}, plate:{available:false}};
        let timing, soundWorks = false;
        let run = null, starts = 0;
        const incident = {id:7, status:'pending', violation_type:'no_helmet', camera_location:'Test',
            violation_datetime:'2026-12-16T12:00:00', plate_image_path:'plate.jpg',
            plate_suggestion:'529VXL',plate_number:null};
        const lookups = [];
        const sample = path.join(web,'img/road-monitoring.webp');
        await page.route('**/*', async route => {
            const req = route.request();
            const u = new URL(req.url());
            if (u.origin !== origin) return route.abort();
            const p = u.pathname;
            const ok = obj => route.fulfill({json:{success:true, ...obj}});
            if (p === '/api/admin/check-session') return ok({authenticated:true,csrf_token:'local-test'});
            if (p.startsWith('/api/evidence/') || p.endsWith('.jpg'))
                return route.fulfill({path:sample, headers:{'X-Photo-SHA256':'a'.repeat(64)}});
            if (p === '/api/violations/7') {
                if (req.method() === 'GET') return ok({data:incident});
                const data = req.postDataJSON();
                if (req.headers()['x-csrf-token'] !== 'local-test' || !data.confirm_plate ||
                    data.previous_plate !== incident.plate_number) return route.fulfill({status:409});
                incident.plate_number = data.plate_number;
                return ok({plate_number:incident.plate_number});
            }
            if (p.startsWith('/api/lto/')) {
                lookups.push([p, req.method(), req.postDataJSON()?.confirmed_plate]);
                if (lookups.length > 1) return route.fulfill({status:503});
                return ok({found:true,data:{plate_number:incident.plate_number,owner_name:'Fixture Owner'}});
            }
            if (p === '/api/health') return ok({detection:{ready:true,models_ready:true,feeds:{}},camera:{cameras:{}}});
            if (p === '/api/dashboard/stats') return ok({data:{pending_count:0}});
            if (p === '/api/cameras/pairs') return ok({data:[{pair_id:'one',pair_name:'Replay Test',
                main_camera:{camera_name:'TEST CAMERA', test_only:true, active_status:1, ip_address:'127.0.0.1',rtsp_path:'test',rtsp_port:8554}}]});
            if (p.startsWith(base) && req.method() === 'POST' && req.headers()['x-csrf-token'] !== 'local-test')
                return route.fulfill({status:403});
            if (p === base+'/replay') return ok({run,selection,dual,busy:run?.status==='running',max_bytes:5000000});
            if (p === base+'/replay/video') {
                const raw = req.postDataBuffer().toString();
                const role = ['helmet','plate'].find(key => raw.includes(key+'.mp4'));
                if (role) {
                    dual[role] = {available:true, version:role+'-id',name:role+'.mp4',duration:8};
                    return ok({role,selection:dual[role]});
                }
                const upload = raw.includes('ride and passenger.mp4');
                selection = {...selection, version:upload?'picked':'default',name:upload?'ride and passenger.mp4':'road.mp4'};
                return ok({selection});
            }
            if (p === base+'/replay/sync') {
                if (!soundWorks) return route.fulfill({status:422,json:{success:false,error:'No clear shared sound found.'}});
                return ok({timing:{helmet_time:1.5,plate_time:3.25}});
            }
            if (p === base+'/replay/start') {
                const data = req.postDataJSON();
                if (data.mode === 'dual') {
                    timing = data;
                    run = {id:'b'.repeat(32),filename:dual.helmet.name,status:'running',created_at:1719001010,
                        progress:{replay:true,dual:true,duration:6.25,seconds:2,alerts:0,plate_name:dual.plate.name,
                            ...data},alerts:[]};
                    return ok({data:{id:run.id}});
                }
                if (req.postDataJSON().version !== selection.version) return route.fulfill({status:409});
                starts++;
                run = {id:'a'.repeat(32),filename:selection.name,status:'running',created_at:1719001010,
                    progress:{replay:true,duration:13,seconds:3,alerts:0,helmet_backend:'openvino-gpu',motorcycle_backend:'openvino-gpu'},alerts:[]};
                return ok({data:{id:run.id}});
            }
            if (p.endsWith('/stream')) return route.fulfill({path:path.join(web,'img/road-monitoring.webp')});
            if (p.endsWith('/cancel')) {run.status='cancelled'; return ok({});}
            if (p === base) return ok({data:run?[run]:[],max_bytes:5000000});
            if (p === base+'/'+run?.id) return ok({data:run});
            if (p.startsWith('/api/')) return ok({data:[]});
            if (/^\/(css|img|js)\/[\w.-]+$/.test(p) || p==='/')
                return route.fulfill({path:path.join(web,p==='/'?'index.html':p)});
            return route.abort();
        });
        await page.goto(origin+'/#dashboard');
        const button = id => page.locator('#'+id);
        const waitFor = async (id,text) => page.waitForFunction(([id,text]) =>
            document.getElementById(id)?.textContent.includes(text), [id,text]);
        const check = async name => {
            assert.equal(await page.evaluate(() => document.documentElement.scrollWidth <= window.innerWidth),true);
            if (process.env.REPLAY_SCREENSHOTS) {
                await button(name==='plate-mobile'?'footageRun':'replayTest').screenshot({
                    path:path.join(process.env.REPLAY_SCREENSHOTS, name+'.png')});
            }
        };
        await waitFor('replayFilename','road.mp4');
        await check('controls-desktop');
        await page.evaluate(() => viewViolation(7));
        await button('manualPlateNumber').waitFor();
        assert.equal(await button('manualPlateNumber').inputValue(), '529VXL');
        assert(await button('approveRiderPhoto').isDisabled());
        assert(await button('issueCitationBtn').isDisabled());
        assert.deepEqual(lookups, []);
        await button('manualPlateNumber').fill('529-vxi');
        await button('savePlateNumberBtn').click();
        await waitFor('modalBody','Fixture Owner');
        assert.deepEqual(lookups, [['/api/lto/violations/7/lookup','POST','529VXI']]);
        await button('approveRiderPhoto').check();
        assert(await button('issueCitationBtn').isEnabled());
        await page.setViewportSize({width:390,height:844});
        await button('manualPlateNumber').fill('ABC1234');
        assert(await button('issueCitationBtn').isDisabled());
        assert(await button('exportViolationBtn').isDisabled());
        assert(await page.getByText('Fixture Owner').isHidden());
        assert(await button('modalBody').evaluate(el => el.scrollWidth <= el.clientWidth+1));
        await button('savePlateNumberBtn').click();
        await waitFor('modalBody','lookup unavailable');
        assert.equal(lookups[1][2], 'ABC1234');
        assert(!(await button('modalBody').textContent()).includes('Fixture Owner'));
        const pendingDownload = page.waitForEvent('download');
        await button('exportViolationBtn').click();
        const csv = fs.readFileSync(await (await pendingDownload).path(), 'utf8');
        assert(csv.includes('ABC1234') && !csv.includes('Fixture Owner'));
        await button('closeModal').click();
        await page.evaluate(() => viewViolation(7));
        assert.equal(lookups.length, 2);
        assert(!(await button('modalBody').textContent()).includes('Fixture Owner'));
        await button('closeModal').click();
        await page.setViewportSize({width:1360,height:840});
        const chooser = page.waitForEvent('filechooser');
        await button('chooseReplay').click();
        await (await chooser).setFiles({name:'ride and passenger.mp4',mimeType:'video/mp4',buffer:Buffer.from('fixture')});
        await waitFor('replayFilename','ride and passenger.mp4');
        await page.reload();
        await waitFor('replayFilename','ride and passenger.mp4');
        await page.setViewportSize({width:390,height:844});
        await check('controls-mobile');
        await button('startReplay').click();
        await button('replayPreview').waitFor({state:'visible'});
        assert(await button('chooseReplay').isDisabled());
        await button('stopReplay').click();
        await waitFor('replayStatus','stopped');
        await button('replayDefault').click();
        await waitFor('replayFilename','road.mp4');
        await button('replayDual').click();
        assert(await button('startReplay').isDisabled());
        assert(await button('autoSync').isDisabled());
        await check('dual-empty-mobile');
        for (const role of ['helmet', 'plate']) {
            const pick = page.waitForEvent('filechooser');
            await button(role==='helmet'?'chooseHelmet':'choosePlate').click();
            await (await pick).setFiles({name:role+'.mp4',mimeType:'video/mp4',buffer:
                process.env.REPLAY_TEST_VIDEO ? fs.readFileSync(process.env.REPLAY_TEST_VIDEO) : Buffer.from('fixture')});
            await waitFor(role+'Filename', role+'.mp4');
        }
        if (process.env.REPLAY_TEST_VIDEO) {
            await button('markHelmet').click();
            assert.equal(await button('helmetTime').inputValue(), '0:00');
        }
        await button('helmetTime').fill('0:03.25');
        await button('plateTime').fill('8');
        assert(await button('plateTimeError').isVisible());
        assert(await button('startReplay').isDisabled());
        await button('plateTime').fill('1.5');
        await waitFor('syncSummary','Helmet starts at 0:01.75');
        await button('autoSync').click();
        await waitFor('replayError','No clear shared sound');
        assert.equal(await button('plateTime').inputValue(),'1.5');
        soundWorks = true;
        await button('autoSync').click();
        await waitFor('syncSummary','Plate starts at 0:01.75');
        await check('dual-ready-mobile');
        await page.setViewportSize({width:1360,height:840});
        await check('dual-ready');
        await button('replaySingle').click();
        assert.equal(await button('replayFilename').textContent(),'road.mp4');
        await button('replayDual').click();
        await button('startReplay').click();
        await button('platePreview').waitFor({state:'visible'});
        assert((await button('platePreview').getAttribute('src')).endsWith('/stream?camera=plate'));
        assert(await button('replayPreview').isVisible());
        assert(await button('replaySingle').isDisabled());
        assert.deepEqual(timing, {mode:'dual',version:'helmet-id',plate_version:'plate-id',helmet_time:1.5,plate_time:3.25});
        await check('dual-live');
        await button('stopReplay').click();
        await waitFor('replayStatus','stopped');
        await page.reload();
        await waitFor('replayFilename','road.mp4');
        await button('replayDual').click();
        await waitFor('syncSummary','Plate starts at 0:01.75');
        await button('replaySingle').click();
        await page.setViewportSize({width:390,height:844});
        await button('startReplay').click();
        await button('replayPreview').waitFor({state:'visible'});
        run.status='completed';
        run.alerts=[{image:'alert-1.jpg',evidence_seconds:1,confirmed_seconds:2,confidence:.9,
            violation_type:'no_helmet',plate_image:'alert-1-plate.jpg'}];
        run.message='Review ready';
        await waitFor('replayStatus','Last replay');
        assert(await button('startReplay').isEnabled());
        assert(await button('replayScreen').isHidden());
        assert.equal(starts,2);
        await button('replayHistory').click();
        await waitFor('runTitle','Replay · road.mp4');
        await waitFor('testAlerts','Read the plate image manually');
        run.alerts[0].plate_suggestion='529VXI';
        await page.evaluate(() => footageTests.refresh());
        await waitFor('testAlerts','Unconfirmed plate suggestion · 529VXI');
        assert(await page.locator('.test-plate img').isVisible());
        assert.equal(lookups.length, 2);
        await check('plate-mobile');
        assert.deepEqual(errors,[]);
        console.log('Replay controls passed at desktop and mobile widths.');
    } finally { await browser.close(); }
})().catch(error=>{ console.error(error); process.exitCode=1; });
