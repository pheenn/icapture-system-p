/* One private test can run while the admin moves between dashboard pages. */
const footageTests = (() => {
    const base = '/api/footage-tests';
    const el = id => document.getElementById(id);
    const active = status => ['preparing', 'running', 'exporting'].includes(status);
    const statusNames = {preparing:'Preparing', running:'Running', exporting:'Encoding review',
        completed:'Completed', cancelled:'Cancelled', failed:'Failed', interrupted:'Interrupted'};
    let selected = null, lastRun = null, timer, previewTimer, revision = 0, limit = 0, submitting = false;
    let queueAvailable = false, previewRevision = 0;
    const shown = () => document.getElementById('footage-page').classList.contains('active');
    const url = (id, file) => base + '/' + id + '/media/' + file;
    const runLabel = run => run.progress.dual ? 'Dual replay · '+run.filename+' + '+run.progress.plate_name :
        (run.progress.replay ? 'Replay · ' : '') + run.filename;
    const clock = n => {
        if (n == null) return '—';
        const s = Math.floor(n);
        return Math.floor(s / 60) + ':' + String(s % 60).padStart(2,'0');
    };

    async function api(path = '', options = {}) {
        const response = await window.iCaptureAuth.fetch(base + path, options);
        const data = await response.json().catch(() => ({}));
        if (!response.ok || !data.success) throw new Error(data.error || 'Unable to load test data. Try again.');
        return data;
    }

    function stopPreviews() {
        previewRevision++;
        clearTimeout(previewTimer);
        previewTimer = null;
        for (const id of ['sourcePreview', 'analysisPreview']) {
            const img = el(id);
            const previous = img.getAttribute('src');
            if (previous?.startsWith('blob:')) URL.revokeObjectURL(previous);
            img.hidden = true;
            img.removeAttribute('src');
        }
    }

    function unloadMedia() {
        stopPreviews();
        const video = el('runVideo');
        if (video.hasAttribute('src')) {
            video.pause();
            video.removeAttribute('src');
            video.load();
        }
        video.hidden = true;
    }

    function select(id) {
        if (selected !== id) {
            selected = id;
            lastRun = null;
            unloadMedia();
            el('footageRun').hidden = true;
            gallery?.destroy();
            gallery = null;
            delete el('testAlerts').dataset.signature;
            videoMode = false;
        }
    }

    function renderHistory(runs) {
        const history = el('footageHistory');
        const signature = JSON.stringify(runs.map(r => [r.id,r.status,r.id===selected]));
        if (history.dataset.signature === signature) return;
        history.dataset.signature = signature;
        history.replaceChildren();
        if (!runs.length) {
            const p = document.createElement('p');
            p.className = 'empty-line';
            p.textContent = 'Your completed footage tests will appear here.';
            history.append(p);
        }
        for (const run of runs) {
            const button = document.createElement('button');
            button.className = 'history-row';
            button.dataset.run = run.id;
            button.setAttribute('aria-current', String(run.id === selected));
            const name = document.createElement('strong');
            name.textContent = runLabel(run);
            const date = document.createElement('time');
            date.textContent = new Date(run.created_at * 1000).toLocaleString();
            const state = document.createElement('span');
            state.className = 'status-pill ' + run.status;
            state.textContent = statusNames[run.status];
            button.append(name,date,state);
            history.append(button);
        }
    }

    function startPreviews(run) {
        if (previewTimer != null) return;
        const generation = ++previewRevision;
        const source = el('sourcePreview').closest('figure');
        source.hidden = Boolean(run.progress.replay && !run.progress.dual);
        source.querySelector('figcaption').textContent = run.progress.dual ? 'License plate' : 'Playback';
        el('analysisPreview').closest('figure').querySelector('figcaption').textContent =
            run.progress.dual ? 'Helmet detection' : 'Tracked preview';
        if (run.progress.dual) source.parentElement.append(source);
        else source.parentElement.prepend(source);
        const tick = async () => {
            if (generation !== previewRevision) return;
            if (!shown() || selected !== run.id || lastRun?.status !== 'running' || document.hidden) {
                previewTimer = null;
                return;
            }
            const started = performance.now();
            const views = [['analysisPreview','analysis.jpg']];
            if (!run.progress.replay || run.progress.dual) views.push(['sourcePreview','preview.jpg']);
            await Promise.allSettled(views.map(async ([id,file]) => {
                const img = el(id);
                const response = await window.iCaptureAuth.fetch(url(run.id,file),{cache:'no-store'});
                if (!response.ok) return;
                const blob = await response.blob();
                if (generation !== previewRevision || selected !== run.id || lastRun?.status !== 'running' || !shown()) return;
                const prev = img.getAttribute('src');
                img.src = URL.createObjectURL(blob);
                img.hidden = false;
                if (prev?.startsWith('blob:')) URL.revokeObjectURL(prev);
            }));
            if (generation === previewRevision) previewTimer = setTimeout(tick, Math.max(0, 1000/12 - (performance.now()-started)));
        };
        previewTimer = setTimeout(tick,0);
    }

    const photosFor = alert => alert.photos?.length ? alert.photos : [alert];
    const clipTime = value => {
        const ticks = Math.round(Number(value) * 100);
        return Number.isFinite(ticks) ? clock(ticks / 100) + '.' + String(ticks % 100).padStart(2,'0') : '';
    };
    let gallery = null, alertKey = null, videoMode = false;

    function changeFormat(toVideo) {
        videoMode = toVideo;
        const video = el('runVideo');
        if (!toVideo) video.pause();
        video.hidden = !toVideo;
        el('testAlerts').hidden = toVideo && Boolean(lastRun?.alerts.length);
        el('showPhotos').setAttribute('aria-pressed', String(!toVideo));
        el('showVideo').setAttribute('aria-pressed', String(toVideo));
        el('reviewHeading').textContent = toVideo ? 'Annotated video' : 'Captured photos';
    }

    function renderAlerts(run) {
        const root = el('testAlerts');
        const completed = run.status === 'completed';
        const signature = JSON.stringify([run.id, run.status,
            run.alerts.map(a => [a.image, a.plate_image, a.plate_suggestion])]);
        if (root.dataset.signature === signature) return;
        const sameRun = root.dataset.runId === run.id;
        root.dataset.signature = signature;
        root.dataset.runId = run.id;
        const count = run.alerts.length;
        const total = run.alerts.reduce((sum, a) => sum + photosFor(a).length, 0);
        el('runAlertCount').textContent = count+' alert'+(count === 1 ? '' : 's')+' · '+total+' photo'+(total === 1 ? '' : 's');
        el('reviewSwitch').hidden = !completed || !count;
        if (!sameRun || completed) el('runDetails').open = !completed;
        changeFormat(completed && (!count || (sameRun && videoMode)));
        if (!count) {
            gallery?.destroy();
            gallery = null;
            alertKey = null;
            root.innerHTML = '<p class="empty-line">'+(run.status === 'running' ? 'Checking frames for possible violations.'
                : completed ? 'No riders were flagged in this run.' : 'No test alerts recorded.')+'</p>';
            return;
        }

        if (!sameRun || !gallery) {
            gallery?.destroy();
            alertKey = null;
            root.innerHTML = `
                <div class="alert-review">
                    <div class="alert-list" role="group" aria-label="Select an alert"></div>
                    <select class="alert-picker" aria-label="Select an alert"></select>
                    <div class="alert-current">
                        <div class="alert-summary">
                            <div aria-live="polite"><h4></h4><p></p></div>
                            <button class="text-button" type="button" id="locatePhoto">
                                <svg class="icon" aria-hidden="true"><use href="#ic-footage"></use></svg>View in video
                            </button>
                        </div>
                        <div class="alert-photos"></div>
                        <div class="test-plate">
                            <img hidden alt="Plate crop for this test alert">
                            <span aria-live="polite"></span>
                        </div>
                    </div>
                </div>`;
            el('locatePhoto').onclick = () => {
                const video = el('runVideo');
                const seconds = gallery.current().seconds;
                changeFormat(true);
                video.pause();
                video.currentTime = seconds;
                video.focus();
            };
        }
        const list = root.querySelector('.alert-list');
        const picker = root.querySelector('.alert-picker');
        const summary = root.querySelector('.alert-summary');
        el('locatePhoto').hidden = !completed;
        function chooseAlert(alert) {
            const plate = root.querySelector('.test-plate img');
            plate.hidden = !alert.plate_image;
            if (alert.plate_image) plate.src = url(run.id, alert.plate_image);
            else plate.removeAttribute('src');
            root.querySelector('.test-plate span').textContent = !alert.plate_image
                ? (run.progress.dual && active(run.status) ? 'Checking the plate camera…' : 'No plate matched to this rider.')
                : alert.plate_suggestion ? 'Unconfirmed plate suggestion · '+alert.plate_suggestion
                    : 'Read the plate image manually.';
            if (alertKey === alert.image) return;
            gallery?.destroy();
            alertKey = alert.image;
            picker.value = alertKey;
            for (const row of list.children) row.setAttribute('aria-pressed', String(row.dataset.key === alertKey));
            summary.querySelector('h4').textContent = violationName(alert.violation_type);
            const reason = (alert.review_reason || 'Repeated detections').replace('Single photo', 'One detection');
            summary.querySelector('p').textContent = reason+' · '+Math.round(alert.confidence*100)+
                '% confidence · Flagged at '+clipTime(alert.confirmed_seconds);
            const items = photosFor(alert).map((v,i) => ({
                url: url(run.id,v.image),
                short: v.context_only ? 'Nearby' : 'Photo '+(i+1),
                title: v.context_only ? 'Nearby frame' : v.selected_for_clarity ? 'Selected for clarity'
                    : v.original_detection ? 'Original detection' : 'Photo '+(i+1),
                time: clipTime(v.evidence_seconds), seconds: Number(v.evidence_seconds),
                context: v.context_only, blur: v.blur_warning
            }));
            gallery = RiderGallery.mount(root.querySelector('.alert-photos'), items, {
                description: alert.photos?.length ? 'Detection photos show the motorcycle on the left and a head close-up on the right.' : ''
            });
        }

        // Preserve the selected image, zoom and keyboard focus as new alerts arrive.
        picker.replaceChildren();
        run.alerts.forEach((alert,index) => {
            const n = photosFor(alert).length;
            const name = 'Alert '+String(index+1).padStart(2,'0');
            const detail = clipTime(alert.evidence_seconds)+' · '+n+' photo'+(n === 1 ? '' : 's');
            picker.add(new Option(name+' · '+detail, alert.image, false, alert.image === alertKey));
            if (list.children[index]?.dataset.key === alert.image) {
                list.children[index].onclick = () => chooseAlert(alert);
                return;
            }
            const button = document.createElement('button');
            button.type = 'button';
            button.dataset.key = alert.image;
            button.setAttribute('aria-pressed', String(alert.image === alertKey));
            const img = new Image();
            img.alt = '';
            img.loading = 'lazy';
            img.onerror = () => { img.hidden = true; };
            img.src = url(run.id,alert.image);
            const label = document.createElement('span');
            label.textContent = name;
            const info = document.createElement('small');
            info.textContent = detail;
            label.append(info);
            button.append(img, label);
            button.onclick = () => chooseAlert(alert);
            list.insertBefore(button,list.children[index] || null);
        });
        picker.onchange = () => chooseAlert(run.alerts[picker.selectedIndex]);
        while (list.children.length > count) list.lastChild.remove();
        chooseAlert(run.alerts.find(a => a.image === alertKey) || run.alerts[0]);
    }

    function renderRun(run) {
        lastRun = run;
        const p = run.progress;
        el('footageRun').hidden = false;
        el('runTitle').textContent = runLabel(run);
        el('runName').textContent = new Date(run.created_at*1000).toLocaleString() +
            (p.dual ? ' · Sync marks · Helmet '+clipTime(p.helmet_time)+' · Plate '+clipTime(p.plate_time) : '');
        el('runStatus').className = 'status-pill ' + run.status;
        el('runStatus').textContent = statusNames[run.status];
        let message = run.message;
        if (run.status === 'running' && p.duration && p.seconds >= p.duration) {
            message = 'Playback finished. Completing helmet checks on captured frames.';
        }
        if (run.status === 'completed' && p.skipped > 0) {
            message += '. Analysis kept up with ' + p.analyzed + ' of ' + (p.analyzed + p.skipped) +
                ' scheduled samples. The review includes the full recording.';
        }
        if (el('runMessage').textContent !== message) el('runMessage').textContent = message;
        el('runMessage').hidden = run.status === 'completed' && message === 'Review ready';
        const bar = el('runProgress');
        bar.hidden = !active(run.status);
        if (run.status === 'running' && p.duration) {
            bar.max = p.duration;
            bar.value = p.analyzed_seconds || 0;
        } else bar.removeAttribute('value');
        el('runPreviews').hidden = run.status !== 'running';
        if (run.status === 'running') startPreviews(run);
        else if (previewTimer != null) stopPreviews();
        const video = el('runVideo');
        if (run.status === 'completed' && video.getAttribute('src') !== url(run.id,'review.mp4')) {
            video.src = url(run.id,'review.mp4');
            video.hidden = !videoMode;
        }
        const metrics = [['Clip time',clock(p.seconds)+' / '+clock(p.duration)],['Decoded frames',p.decoded],
            ['Analyzed samples',p.analyzed],['Skipped samples',p.skipped],['Analysis rate',p.analysis_fps == null ? null : p.analysis_fps+' fps']];
        el('runMetrics').innerHTML = metrics.map(([name,value]) =>
            '<div><dt>'+name+'</dt><dd>'+escapeHtml(value ?? '—')+'</dd></div>').join('');
        const inProgress = active(run.status);
        const pending = inProgress ? 'Waiting' : 'Incomplete';
        const checks = [
            ['Video decoding', p.decoded_ok ? 'Complete' : inProgress && p.decoded ? 'Reading frames' : pending],
            ['Local detectors', p.inference_ok ? 'Inference complete' : inProgress && p.analyzed ? 'Analyzing' : p.models ? 'Loaded' : pending],
            ['Evidence storage', run.alerts.length ? run.alerts.length+' saved' : inProgress ? 'Waiting for alerts' : 'No alerts saved'],
            ['Review export', p.export_ok && run.status === 'completed' ? 'Ready' : run.status === 'exporting' ? 'Encoding' : pending]
        ];
        el('runChecks').innerHTML = checks.map(([name,value]) => '<li>'+name+' <strong>'+value+'</strong></li>').join('');
        renderAlerts(run);
        el('cancelFootage').hidden = !active(run.status);
        el('deleteFootage').hidden = active(run.status);
    }

    function syncUploadButton() {
        el('startFootage').disabled = submitting || !queueAvailable || !el('videoFile').files.length;
    }

    async function refresh(reveal = false) {
        clearTimeout(timer);
        if (!shown() || document.hidden) return;
        const generation = ++revision;
        try {
            const result = await api();
            if (generation !== revision || !shown()) return;
            const runs = result.data;
            limit = result.max_bytes;
            el('fileHint').textContent = 'MP4, MOV, M4V, AVI, MKV or WebM · Up to '+Math.round(limit/1048576)+' MiB';
            const busy = runs.some(r => active(r.status));
            queueAvailable = !busy;
            syncUploadButton();
            el('videoFile').disabled = submitting || busy;
            if (!runs.some(r => r.id===selected)) select(runs[0]?.id || null);
            renderHistory(runs);
            if (selected) {
                const id = selected;
                const detail = await api('/'+id);
                if (generation !== revision || selected !== id || !shown()) return;
                renderRun(detail.data);
                if (reveal === true) {
                    el('footageRun').focus({preventScroll:true});
                    el('footageRun').scrollIntoView({block:'start'});
                }
            } else {
                el('footageRun').hidden = true;
                el('uploadPanel').open = true;
            }
            el('footageHistory').removeAttribute('aria-busy');
            if (el('uploadFeedback').dataset.pollError) {
                delete el('uploadFeedback').dataset.pollError;
                el('uploadFeedback').textContent = '';
            }
            timer = setTimeout(refresh,busy ? 850 : 12000);
        } catch (error) {
            if (generation !== revision || !shown()) return;
            queueAvailable = false;
            syncUploadButton();
            el('uploadFeedback').textContent = error.message+' Retrying…';
            el('uploadFeedback').dataset.pollError = 'true';
            timer = setTimeout(refresh,3500);
        }
    }

    function leave() {
        revision++;
        clearTimeout(timer);
        unloadMedia();
    }

    document.addEventListener('DOMContentLoaded', () => {
        el('showPhotos').onclick = () => changeFormat(false);
        el('showVideo').onclick = () => changeFormat(true);
        const input = el('videoFile');
        const drop = el('footageDrop');
        input.addEventListener('change', syncUploadButton);
        drop.addEventListener('dragover', e => {
            e.preventDefault();
            const accepts = !input.disabled && !submitting;
            e.dataTransfer.dropEffect = accepts ? 'copy' : 'none';
            drop.classList.toggle('dragging', accepts);
        });
        drop.addEventListener('dragleave', e => {
            if (!drop.contains(e.relatedTarget)) drop.classList.remove('dragging');
        });
        drop.addEventListener('drop', e => {
            e.preventDefault();
            drop.classList.remove('dragging');
            if (input.disabled || submitting) return;
            if (e.dataTransfer.files.length !== 1) {
                el('uploadFeedback').textContent = 'Drop one video file at a time.';
                return;
            }
            input.files = e.dataTransfer.files;
            el('uploadFeedback').textContent = '';
            syncUploadButton();
        });
        el('footageForm').addEventListener('submit', async e => {
            e.preventDefault();
            if (submitting) return;
            const file = el('videoFile').files[0];
            if (!file) return;
            if (limit && file.size > limit) {
                el('uploadFeedback').textContent = 'Choose a smaller video. '+el('fileHint').textContent;
                return;
            }
            submitting = true;
            el('startFootage').disabled = true;
            el('uploadFeedback').textContent = 'Uploading and checking your recording…';
            const body = new FormData();
            body.append('video', file);
            try {
                const result = await api('',{method:'POST',body});
                select(result.data.id);
                el('videoFile').value = '';
                el('uploadPanel').open = false;
                el('uploadFeedback').textContent = 'Test started. You can return to this page while it runs.';
            } catch (error) { el('uploadFeedback').textContent = error.message; }
            finally { submitting = false; await refresh(); }
        });
        el('footageHistory').addEventListener('click', e => {
            const button = e.target.closest('[data-run]');
            if (button) { select(button.dataset.run); refresh(true); }
        });
        for (const [id, cancelling] of [['cancelFootage',true],['deleteFootage',false]]) {
            el(id).addEventListener('click', async () => {
                if (!selected || !confirm(cancelling ? 'Stop this test before the review is complete?' : 'Delete this test, its video review, and its evidence images?')) return;
                const key = selected;
                el(id).disabled = true;
                try {
                    if (!cancelling) unloadMedia();
                    await api('/'+key+(cancelling ? '/cancel' : ''), {method:cancelling ? 'POST' : 'DELETE'});
                    if (!cancelling) select(null);
                    el('uploadFeedback').textContent = cancelling ? 'Stopping the test…' : 'Test deleted.';
                } catch (error) { el('uploadFeedback').textContent = error.message; }
                finally { el(id).disabled = false; await refresh(); }
            });
        }
        document.addEventListener('visibilitychange', () => { if (shown()) document.hidden ? leave() : refresh(); });
    });
    return {refresh, leave, select};
})();
