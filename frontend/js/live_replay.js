/* Replay is an authenticated, private camera run. Polling never starts a job. */
const liveReplay = (() => {
    const base = '/api/footage-tests';
    const el = id => document.getElementById(id);
    const visible = () => !document.hidden && el('dashboard-page').classList.contains('active');
    const choose = el('chooseReplay'), input = el('replayInput'), start = el('startReplay');
    const stop = el('stopReplay'), reset = el('replayDefault'), preview = el('replayPreview');
    const plate = el('platePreview'), singleMode = el('replaySingle'), dualMode = el('replayDual');
    const history = el('replayHistory'), bar = el('replayProgress');
    const pair = createReplayPair(upload, () => { actionError = ''; render(); });
    let state, timer, revision = 0, sending = false, actionError = '', cancelling, dual = false;
    const clock = n => Math.floor(n / 60) + ':' + String(Math.floor(n % 60)).padStart(2,'0');

    async function api(path, options = {}) {
        const response = await window.iCaptureAuth.fetch(base + path, {cache:'no-store', ...options});
        const data = await response.json().catch(() => ({}));
        if (!response.ok || !data.success) {
            if (response.status === 404 && path === '/replay')
                throw new Error('Restart iCapture to load the new replay controls.');
            throw new Error(data.error || 'Could not reach the replay service. Check the connection.');
        }
        return data;
    }

    function feedback(text, error = '') {
        const status = el('replayStatus');
        if (text !== status.textContent) status.textContent = text;
        el('replayError').textContent = error;
        el('replayError').hidden = !error;
    }

    function stream(key, both = false) {
        const screen = el('replayScreen');
        screen.hidden = !key;
        screen.classList.toggle('paired', both);
        el('plateScreen').hidden = !both;
        el('replayLabel').textContent = both ? '1 · HELMET DETECTION' : 'TEST CAMERA';
        for (const image of [preview,plate]) {
            if (key && (image === preview || both)) {
                if (image.dataset.run === key) continue;
                image.dataset.run = key;
                image.src = base + '/' + key + '/stream' + (image === plate ? '?camera=plate' : '');
            } else if (image.hasAttribute('src')) {
                delete image.dataset.run;
                image.removeAttribute('src');
            }
        }
    }

    function disableActions() {
        singleMode.disabled = dualMode.disabled = true;
        choose.disabled = reset.disabled = start.disabled = stop.disabled = true;
        if (state?.dual) pair.render(state.dual, true);
    }

    function render() {
        const {selection, run, busy} = state;
        const active = run && ['preparing','running','exporting'].includes(run.status);
        const playing = run?.status === 'running';
        const p = run?.progress || {};
        const gpu = p.helmet_backend === 'openvino-gpu' && p.motorcycle_backend === 'openvino-gpu';
        if (active) dual = Boolean(p.dual);
        const pairedReady = state.dual && pair.render(state.dual, busy, active && p.dual ? p : null);
        const ready = dual ? pairedReady : selection.available;
        singleMode.disabled = busy;
        dualMode.disabled = busy || !state.dual;
        singleMode.setAttribute('aria-pressed', String(!dual));
        dualMode.setAttribute('aria-pressed', String(dual));
        el('singleFile').hidden = choose.hidden = dual;
        el('dualSetup').hidden = !dual || Boolean(active);
        el('syncSummary').hidden = !dual;
        el('replayHint').textContent = dual ?
            'Only the shared portion plays, once at normal speed. Flagged riders trigger plate checks. Results stay in test history.' :
            'Plays once at the recorded speed. Alerts go only to test history.';
        el('replayFilename').textContent = selection.available ? selection.name : 'No video selected';
        reset.hidden = selection.version === 'default' || !selection.default_available;
        choose.disabled = reset.disabled = busy;
        start.hidden = Boolean(active);
        start.disabled = busy || !ready;
        stop.hidden = !active;
        stop.disabled = Boolean(active && cancelling === run.id);
        history.textContent = run && !active ? 'View last replay' : 'Test history';
        stream(playing ? run.id : null, playing && dual);
        bar.hidden = !active;
        if (playing && p.duration) {
            bar.max = p.duration;
            bar.value = p.seconds || 0;
        } else bar.removeAttribute('value');
        el('replayTime').textContent = playing ? clock(p.seconds || 0) + ' / ' + clock(p.duration) : '';
        let message = '', error = actionError;
        if (active) {
            message = stop.disabled ? 'Stopping replay…' : playing ?
                'Playing · ' + (gpu ? 'Intel GPU' : 'Local detection') + ' · ' +
                (p.alerts || 0) + (p.alerts === 1 ? ' test alert' : ' test alerts') : run.message + '…';
            if (!stop.disabled && run.status === 'preparing' && run.message.startsWith('Loading'))
                message += ' The first start can take about a minute.';
        } else if (busy) message = 'Another footage test is running. Wait for it to finish or stop it in Test history.';
        else if (!ready && !dual) message = 'Choose a video before starting the replay.';
        else if (run?.status === 'completed') {
            message = 'Last replay · ' + run.filename + (p.dual ? ' + '+p.plate_name : '') + ' · ' +
                p.alerts + (p.alerts === 1 ? ' test alert' : ' test alerts') +
                (p.dual ? (p.alerts ? ' · ' + (p.plate_crops || 0) + (p.plate_crops === 1 ? ' plate image' : ' plate images')
                    : ' · No plate check triggered') : '');
        } else if (run?.status === 'failed' || run?.status === 'interrupted') {
            error ||= 'Last replay · ' + run.message;
        } else if (run?.status === 'cancelled') message = 'Last replay stopped.';
        feedback(message, error);
    }

    async function refresh() {
        clearTimeout(timer);
        if (!visible() || sending) return;
        const current = ++revision;
        try {
            const next = await api('/replay');
            if (current !== revision || !visible()) return;
            state = next;
            render();
            timer = setTimeout(refresh, state.busy ? 450 : 10000);
        } catch (error) {
            if (current !== revision) return;
            disableActions();
            stream(null);
            bar.hidden = true;
            feedback('', error.message);
            timer = setTimeout(refresh, 5000);
        }
    }

    async function send(path, options, label, onSuccess) {
        if (sending) return;
        sending = true;
        revision++;
        clearTimeout(timer);
        actionError = '';
        disableActions();
        pair.pause();
        feedback(label);
        bar.hidden = false;
        bar.removeAttribute('value');
        try {
            const data = await api(path, {method:'POST', ...options});
            if (data.selection) {
                if (data.role === 'helmet' || data.role === 'plate') state.dual[data.role] = data.selection;
                else state.selection = data.selection;
            }
            onSuccess?.(data);
            cancelling = path.endsWith('/cancel') ? state.run.id : null;
        } catch (error) {
            actionError = error.message;
        } finally {
            sending = false;
            refresh();
        }
    }

    function upload(file, role, onSuccess) {
        if (file.size > state.max_bytes) {
            actionError = 'Choose a video up to ' + Math.floor(state.max_bytes/1048576) + ' MiB.';
            render();
            return;
        }
        const body = new FormData();
        body.append('role', role);
        body.append('video', file);
        send('/replay/video', {body}, 'Saving and checking ' + file.name + '…', onSuccess);
    }
    choose.onclick = () => input.click();
    input.onchange = () => {
        const file = input.files[0];
        input.value = '';
        if (file) upload(file, 'single');
    };
    reset.onclick = () => {
        const body = new FormData();
        body.append('default','1');
        send('/replay/video', {body}, 'Selecting road.mp4…');
    };
    function setMode(value) {
        if (!state || sending) return;
        pair.pause();
        dual = value;
        actionError = '';
        render();
    }
    singleMode.onclick = () => setMode(false);
    dualMode.onclick = () => setMode(true);
    const json = data => ({headers:{'Content-Type':'application/json'}, body:JSON.stringify(data)});
    el('autoSync').onclick = () => send('/replay/sync', json(pair.payload(state.dual)),
        'Looking for a shared sound…', data => pair.setMatch(data.timing));
    start.onclick = () => {
        if (dual && el('replayTest').getBoundingClientRect().top < 60)
            el('replayTest').scrollIntoView({block:'start'});
        send('/replay/start', json(dual ? pair.payload(state.dual) : {version:state.selection.version}), 'Starting replay…');
    };
    stop.onclick = () => send('/' + state.run.id + '/cancel', {}, 'Stopping replay…');
    history.onclick = () => footageTests.select(state?.run?.id || null);
    preview.onerror = () => { delete preview.dataset.run; };
    plate.onerror = () => { delete plate.dataset.run; };
    function leave() {
        revision++;
        clearTimeout(timer);
        pair.pause();
        stream(null);
    }
    document.addEventListener('visibilitychange', () => visible() ? refresh() : leave());
    return {refresh, leave};
})();
