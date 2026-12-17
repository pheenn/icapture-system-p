/* The report view and its CSV share the same filtered snapshot. */
let currentReportRange = 'today';
let reportRows = [], reportPeriod, reportRequest = 0;

function selectedPeriod(range) {
    const today = new Date();
    if (range === 'custom') {
        const start = document.getElementById('reportStart').value;
        const end = document.getElementById('reportEnd').value;
        if (!start || !end || end < start) throw new Error('Choose an end date on or after the start date.');
        return {start,end};
    }
    const days = {'today':1,'week':7,'month':30,'7days':7,'90days':90}[range] || 1;
    const from = new Date(today);
    from.setDate(today.getDate() - days + 1);
    return {start:formatLocalDate(from),end:formatLocalDate(today)};
}

function tally(rows, key) {
    const groups = new Map();
    for (const row of rows) {
        const value = key(row);
        groups.set(value, (groups.get(value) || 0) + 1);
    }
    return groups;
}

function drawBars(id, entries, empty) {
    const chart = document.getElementById(id);
    chart.replaceChildren();
    if (!entries.length) {
        chart.textContent = empty;
        return;
    }
    const max = Math.max(1, ...entries.map(([,count]) => count));
    for (const [name,count] of entries) {
        const row = document.createElement('div');
        row.className = 'bar-row';
        const label = document.createElement('span');
        label.textContent = name;
        const track = document.createElement('div');
        track.className = 'bar-track';
        const bar = document.createElement('i');
        bar.style.width = (100 * count / max) + '%';
        track.append(bar);
        const value = document.createElement('strong');
        value.textContent = count;
        row.append(label,track,value);
        chart.append(row);
    }
}

function renderReport(rows, period) {
    document.getElementById('totalViolationsToday').textContent = rows.length;
    document.getElementById('activeAlerts').textContent = rows.filter(r=>r.status==='pending').length;
    document.getElementById('citationsIssued').textContent = rows.filter(r=>r.status==='issued').length;
    const singleDay = period.start === period.end;
    const trend = tally(rows, r=>singleDay ? r.violation_datetime.slice(11,13)+':00' : r.violation_datetime.slice(0,10));
    drawBars('reportTrend', [...trend].sort(([a],[b])=>a.localeCompare(b)), 'No incidents in this period.');
    drawBars('reportLocations', [...tally(rows,r=>r.camera_location || 'Unknown location')]
        .sort((a,b)=>b[1]-a[1]), 'No locations to display.');
    document.getElementById('citationsTableBody').innerHTML = rows.slice(0,10).map(r=>'<tr><td>'+
        escapeHtml(r.violation_code || String(r.id))+'</td><td>'+escapeHtml(r.camera_location)+'</td><td>'+
        escapeHtml(violationName(r.violation_type))+'</td><td>'+escapeHtml(formatDateTime(r.violation_datetime))+
        '</td><td>'+escapeHtml(r.status)+'</td></tr>').join('') ||
        '<tr><td colspan="5" class="empty-line">No incidents in this period.</td></tr>';
}

async function fetchReportsData() {
    const requestId = ++reportRequest;
    const status = document.getElementById('reportStatus');
    const exportButton = document.getElementById('exportReportBtn');
    exportButton.disabled = true;
    reportRows = [];
    for (const id of ['totalViolationsToday','activeAlerts','citationsIssued','reportTrend','reportLocations']) {
        document.getElementById(id).textContent = '—';
    }
    document.getElementById('citationsTableBody').replaceChildren();
    status.textContent = 'Loading report…';
    try {
        const period = selectedPeriod(currentReportRange);
        const rows = [], size = 250;
        for (;;) {
            const params = new URLSearchParams({date_from:period.start,date_to:period.end,offset:rows.length,limit:size});
            const response = await window.iCaptureAuth.fetch('/api/violations/?'+params);
            const result = await response.json();
            if (requestId !== reportRequest) return;
            if (!response.ok || !result.success || !Array.isArray(result.data)) throw new Error('Could not load the report.');
            rows.push(...result.data);
            if (result.data.length < size) break;
        }
        reportRows = rows;
        reportPeriod = period;
        renderReport(rows, period);
        status.textContent = period.start === period.end ? period.start : period.start+' through '+period.end;
        exportButton.disabled = !rows.length;
    } catch (error) {
        if (requestId !== reportRequest) return;
        status.textContent = error.message+' ';
        const button = document.createElement('button');
        button.className = 'text-button';
        button.textContent = 'Retry';
        button.onclick = fetchReportsData;
        status.append(button);
    }
}

document.addEventListener('DOMContentLoaded', () => {
    const dates = document.getElementById('customDates');
    const range = selectedPeriod('7days');
    document.getElementById('reportStart').value = range.start;
    document.getElementById('reportEnd').value = range.end;
    document.querySelectorAll('[data-range]').forEach(button => button.onclick = () => {
        currentReportRange = button.dataset.range;
        document.querySelectorAll('[data-range]').forEach(other => {
            other.classList.toggle('active', other===button);
            other.setAttribute('aria-pressed', String(other===button));
        });
        dates.hidden = currentReportRange !== 'custom';
        fetchReportsData();
    });
    dates.onsubmit = e => { e.preventDefault(); fetchReportsData(); };
    for (const input of dates.querySelectorAll('input')) input.oninput = () => {
        reportRequest++;
        document.getElementById('reportStatus').textContent = 'Apply the new dates to refresh the report.';
        document.getElementById('exportReportBtn').disabled = true;
    };
    document.getElementById('exportReportBtn').onclick = () => {
        if (reportRows.length) downloadCSV('icapture_'+reportPeriod.start+'_'+reportPeriod.end+'.csv',
            violationCSVHeaders,reportRows.map(violationToCSVRow));
    };
});
