/* Sync controls use local previews. Only the authenticated test worker reads saved files. */
function createReplayPair(upload, changed) {
    const el = id => document.getElementById(id);
    const roles = ['helmet', 'plate'];
    const clip = role => el(role+'Clip');
    const field = role => el(role+'Time');
    const title = role => role === 'helmet' ? 'Helmet' : 'Plate';
    const summary = el('syncSummary');
    let matched = false;
    const paused = () => roles.forEach(role => clip(role).pause());

    function parse(value) {
        const text = value.trim().replace(',', '.');
        if (!/^(?:\d+|\d+:[0-5]?\d|\d+:[0-5]?\d:[0-5]?\d)(?:\.\d{1,3})?$/.test(text)) return NaN;
        return text.split(':').reduce((s, part) => s*60 + Number(part), 0);
    }
    function clock(n) {
        const ms = Math.round(n * 1000);
        return Math.floor(ms/60000) + ':' + String(Math.floor(ms/1000)%60).padStart(2,'0') +
            (ms%1000 ? '.' + String(ms%1000).padStart(3,'0').replace(/0+$/, '') : '');
    }
    function storeTime(role) {
        const input = field(role);
        try {
            localStorage.setItem('icapture.sync.'+role, JSON.stringify([input.dataset.version, input.value]));
        } catch { /* The current page also works without browser storage. */ }
    }
    function seek(role) {
        const seconds = parse(field(role).value), video = clip(role);
        if (video.readyState && seconds >= 0 && seconds < video.duration) {
            video.pause();
            video.currentTime = seconds;
        }
    }
    function select(role, selection, file) {
        const video = clip(role), input = field(role), version = selection.version || '';
        if (version === input.dataset.version) return;
        matched = false;
        input.dataset.version = version;
        input.value = '';
        try {
            const [saved, value] = JSON.parse(localStorage.getItem('icapture.sync.'+role) || '[]');
            if (version && version === saved) input.value = value;
        } catch { /* Ignore unavailable or damaged preferences. */ }
        video.pause();
        if (video.src.startsWith('blob:')) URL.revokeObjectURL(video.src);
        video.removeAttribute('src');
        video.hidden = true;
        el('mark'+title(role)).hidden = true;
        const note = el(role+'PreviewNote');
        note.hidden = !version || Boolean(file);
        note.textContent = 'Saved video. Choose the file again to preview it here.';
        if (file) {
            video.src = URL.createObjectURL(file);
            video.hidden = false;
        }
    }
    for (const role of roles) {
        const pick = el(role+'Input'), video = clip(role), input = field(role);
        const mark = el('mark'+title(role));
        el('choose'+title(role)).onclick = () => pick.click();
        pick.onchange = () => {
            const file = pick.files[0];
            pick.value = '';
            if (file) upload(file, role, data => select(role, data.selection, file));
        };
        video.onloadedmetadata = () => {
            mark.hidden = false;
            seek(role);
        };
        video.onerror = () => {
            if (!video.getAttribute('src')) return;
            video.hidden = mark.hidden = true;
            const note = el(role+'PreviewNote');
            note.hidden = false;
            note.textContent = 'This browser cannot preview this format. Enter the time or use sound matching.';
        };
        input.oninput = () => {
            matched = false;
            storeTime(role);
            changed();
        };
        input.onchange = () => seek(role);
        mark.onclick = () => {
            video.pause();
            input.value = clock(video.currentTime);
            input.oninput();
        };
    }
    function setMatch(times) {
        for (const role of roles) {
            field(role).value = clock(times[role+'_time']);
            storeTime(role);
            seek(role);
        }
        matched = true;
    }
    function render(selections, locked, running) {
        const both = roles.every(role => selections[role].available);
        el('autoSync').disabled = locked || !both;
        const values = [];
        for (const role of roles) {
            const entry = selections[role];
            select(role, entry);
            const label = entry.available ? entry.name + (entry.duration ? ' · ' + clock(entry.duration) : '') : 'No video selected';
            el(role+'Filename').textContent = label;
            el('choose'+title(role)).disabled = locked;
            const input = field(role);
            input.disabled = el('mark'+title(role)).disabled = locked || !entry.available;
            const n = parse(input.value);
            const error = el(role+'TimeError');
            const invalid = !Number.isFinite(n) || n >= 1e8 || (entry.duration != null && n >= entry.duration);
            error.hidden = !invalid || !input.value;
            error.textContent = !Number.isFinite(n) ? 'Use a time like 0:05.25 or 5.25.' :
                'Choose a time before the video ends' + (entry.duration ? ' at '+clock(entry.duration) : '') + '.';
            input.setAttribute('aria-invalid', String(!error.hidden));
            values.push(invalid ? null : n);
        }
        const [a,b] = values;
        const ready = both && a !== null && b !== null;
        let hint = both ? 'Set both sync times to start.' : 'Choose a video for each camera.';
        if (ready || running) {
            const main = running?.helmet_start ?? Math.max(0,a-b);
            const rear = running?.plate_start ?? Math.max(0,b-a);
            const overlap = running?.duration ?? Math.min(selections.helmet.duration - main, selections.plate.duration - rear);
            hint = (matched && !running ? 'Sound match · ' : '') + 'Helmet starts at ' + clock(main) +
                ' · Plate starts at ' + clock(rear) + (overlap > 0 ? ' · ' + clock(overlap) + ' together' : '');
        }
        if (summary.textContent !== hint) summary.textContent = hint;
        return ready;
    }
    function payload(selections) {
        return {mode:'dual', version:selections.helmet.version, plate_version:selections.plate.version,
            helmet_time:parse(field('helmet').value), plate_time:parse(field('plate').value)};
    }
    return {render, payload, setMatch, pause:paused};
}
