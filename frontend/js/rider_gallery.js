/* Shared by private footage tests and the incident review dialog. */
const RiderGallery = (() => {
    const symbols = {
        back: 'M15 5l-7 7 7 7', next: 'M9 5l7 7-7 7',
        expand: 'M9 4H4v5m11-5h5v5M4 15v5h5m6 0h5v-5',
        close: 'M6 6l12 12M18 6L6 18', minus: 'M5 12h14', plus: 'M5 12h14M12 5v14',
        warning: 'M12 3 2 21h20L12 3ZM12 10v4m0 3v.1'
    };
    const icon = key => '<svg viewBox="0 0 24 24" aria-hidden="true" class="icon"><path d="'+symbols[key]+'"/></svg>';

    function mount(host, items, {initial = 0, onChange, authenticated = false, description = ''} = {}) {
        const panel = document.createElement('section');
        panel.className = 'photo-viewer';
        panel.setAttribute('aria-label', 'Rider photos');
        panel.innerHTML = `
            <div class="photo-tools">
                <div class="photo-nav">
                    <button type="button" data-back aria-label="Previous photo">${icon('back')}</button>
                    <span class="photo-position"></span>
                    <button type="button" data-next aria-label="Next photo">${icon('next')}</button>
                </div>
                <div class="photo-zoom" hidden>
                    <button type="button" data-minus aria-label="Zoom out">${icon('minus')}</button>
                    <button type="button" data-fit aria-label="Reset zoom"></button>
                    <button type="button" data-plus aria-label="Zoom in">${icon('plus')}</button>
                </div>
                <button class="photo-expand" type="button" data-expand>${icon('expand')}Enlarge</button>
                <button class="photo-expand" type="button" data-close hidden>${icon('close')}Close</button>
            </div>
            <div class="photo-stage">
                <div class="photo-feedback"><span role="status"></span><button type="button" data-retry hidden>Retry</button></div>
                <button class="photo-open" type="button" aria-label="Enlarge selected photo" hidden></button>
            </div>
            <div class="photo-caption" aria-live="polite" aria-atomic="true">
                <div><strong class="photo-title"></strong><span class="photo-time"></span></div>
                <span class="photo-warning" hidden>${icon('warning')}Possible blur</span>
                <span class="photo-context" hidden>Comparison only</span>
                <a class="photo-file" target="_blank" rel="noopener" hidden>Open image ↗</a>
            </div>
            <div class="photo-strip" role="group" aria-label="Choose a photo"></div>
            <p class="photo-description"></p>`;
        const dialog = document.createElement('dialog');
        dialog.className = 'photo-dialog';
        dialog.setAttribute('aria-label', 'Enlarged rider photos');
        host.replaceChildren(panel, dialog);
        const get = selector => panel.querySelector(selector);
        const stage = get('.photo-stage');
        const open = get('.photo-open');
        const link = get('.photo-file');
        const strip = get('.photo-strip');
        const feedback = get('.photo-feedback');
        const retry = get('[data-retry]');
        const back = get('[data-back]');
        const next = get('[data-next]');
        const expand = get('[data-expand]');
        const close = get('[data-close]');
        const zoom = get('.photo-zoom');
        const minus = get('[data-minus]');
        const plus = get('[data-plus]');
        const fit = get('[data-fit]');
        let current = -1, revision = 0, objectUrl, controller, scale = 1;
        get('.photo-description').textContent = description;
        strip.hidden = items.length < 2;
        back.hidden = next.hidden = strip.hidden;
        const thumbs = items.map((item, index) => {
            const button = document.createElement('button');
            button.type = 'button';
            const img = new Image();
            img.alt = '';
            img.onerror = () => { img.hidden = true; };
            img.src = item.url;
            const text = document.createElement('span');
            const time = document.createElement('small');
            text.textContent = item.short;
            time.textContent = item.time;
            text.append(time);
            button.append(img, text);
            button.addEventListener('click', () => select(index));
            strip.append(button);
            return button;
        });

        function setZoom(value) {
            scale = Math.min(4, Math.max(1, value));
            const image = open.firstElementChild;
            open.style.width = open.style.height = '100%';
            if (image && scale > 1) {
                const factor = scale * Math.min(stage.clientWidth / image.naturalWidth,
                    stage.clientHeight / image.naturalHeight);
                open.style.width = Math.max(stage.clientWidth, image.naturalWidth * factor)+'px';
                open.style.height = Math.max(stage.clientHeight, image.naturalHeight * factor)+'px';
            }
            fit.textContent = scale === 1 ? 'Fit' : Math.round(scale * 100)+'%';
            minus.disabled = fit.disabled = scale === 1;
            plus.disabled = scale === 4 || open.hidden;
            open.setAttribute('aria-label', !dialog.open ? 'Enlarge selected photo'
                : scale === 1 ? 'Zoom in' : 'Reset zoom');
            stage.scrollLeft = (stage.scrollWidth - stage.clientWidth) / 2;
            stage.scrollTop = (stage.scrollHeight - stage.clientHeight) / 2;
        }

        function showLarge() {
            if (dialog.open || open.hidden) return;
            dialog.append(panel);
            expand.hidden = true;
            close.hidden = zoom.hidden = false;
            dialog.showModal();
            setZoom(1);
            close.focus();
        }

        function restore() {
            if (dialog.open || !host.isConnected || panel.parentNode !== dialog) return;
            host.prepend(panel);
            close.hidden = zoom.hidden = true;
            expand.hidden = false;
            setZoom(1);
            (expand.disabled ? retry.hidden ? next : retry : expand).focus({preventScroll:true});
        }

        function cleanup() {
            revision++;
            controller?.abort();
            if (objectUrl) URL.revokeObjectURL(objectUrl);
            objectUrl = null;
        }

        async function select(index, force = false) {
            if (index === current && !force) return;
            cleanup();
            const version = revision;
            current = index;
            const item = items[index];
            onChange?.(item, null);
            open.hidden = link.hidden = retry.hidden = true;
            setZoom(1);
            expand.disabled = true;
            open.replaceChildren();
            feedback.hidden = false;
            feedback.querySelector('span').textContent = 'Loading photo…';
            get('.photo-position').textContent = (index+1)+' of '+items.length;
            get('.photo-title').textContent = item.title;
            get('.photo-time').textContent = item.time;
            get('.photo-warning').hidden = !item.blur;
            get('.photo-context').hidden = !item.context;
            thumbs.forEach((button,i) => button.setAttribute('aria-pressed', String(index === i)));
            try {
                let src = item.url, digest = null;
                if (authenticated) {
                    controller = new AbortController();
                    const response = await window.iCaptureAuth.fetch(src, {cache:'no-store', signal:controller.signal});
                    digest = response.headers.get('X-Photo-SHA256');
                    if (!response.ok || !/^[a-f0-9]{64}$/.test(digest)) throw new Error();
                    const blob = await response.blob();
                    if (version !== revision || !host.isConnected) return;
                    src = objectUrl = URL.createObjectURL(blob);
                }
                const image = new Image();
                image.alt = item.context ? 'Nearby frame for comparison' : 'Rider and motorcycle';
                image.draggable = false;
                image.src = src;
                await image.decode();
                if (version !== revision || !host.isConnected) return;
                open.replaceChildren(image);
                link.href = src;
                feedback.hidden = true;
                open.hidden = link.hidden = expand.disabled = plus.disabled = false;
                const thumbnail = thumbs[index].querySelector('img');
                if (thumbnail.hidden) {
                    thumbnail.src = src;
                    thumbnail.hidden = false;
                }
                onChange?.(item, digest);
            } catch {
                if (version !== revision || !host.isConnected) return;
                feedback.querySelector('span').textContent = 'Photo unavailable.';
                retry.hidden = false;
            }
        }

        function move(step) {
            select((current + step + items.length) % items.length);
        }
        back.onclick = () => move(-1);
        next.onclick = () => move(1);
        retry.onclick = () => select(current, true);
        expand.onclick = showLarge;
        // Touch devices can pan the scrollable stage directly. Allow mouse dragging too.
        let drag, moved = false;
        open.onpointerdown = event => {
            moved = false;
            if (scale === 1 || event.pointerType !== 'mouse' || event.button !== 0) return;
            drag = {x:event.clientX, y:event.clientY, left:stage.scrollLeft, top:stage.scrollTop};
            open.setPointerCapture(event.pointerId);
        };
        open.onpointermove = event => {
            if (!drag) return;
            const dx = drag.x - event.clientX, dy = drag.y - event.clientY;
            if (!moved && Math.hypot(dx,dy) < 4) return;
            moved = true;
            stage.scrollTo(drag.left + dx, drag.top + dy);
        };
        open.onlostpointercapture = () => { drag = null; };
        open.onclick = event => {
            if (moved && event.detail) return;
            if (dialog.open) setZoom(scale === 1 ? 2 : 1);
            else showLarge();
        };
        plus.onclick = () => setZoom(scale + .5);
        minus.onclick = () => setZoom(scale - .5);
        fit.onclick = () => setZoom(1);
        panel.addEventListener('keydown', event => {
            if (event.altKey || event.ctrlKey || event.metaKey || items.length < 2) return;
            if (!['ArrowLeft','ArrowRight'].includes(event.key)) return;
            event.preventDefault();
            move(event.key === 'ArrowLeft' ? -1 : 1);
            if (strip.contains(event.target)) thumbs[current].focus();
        });
        close.onclick = () => dialog.close();
        dialog.addEventListener('close', restore);
        select(initial);
        return {
            destroy() {
                cleanup();
                if (dialog.open) dialog.close();
                panel.remove();
                dialog.remove();
            },
            current: () => items[current]
        };
    }

    return {mount};
})();
