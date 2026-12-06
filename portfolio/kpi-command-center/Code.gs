/**
 * KPI Command Center - Google Apps Script version (stays inside Google Workspace).
 * Setup: set the three IDs below, then run installTrigger() once.
 *   DROPS_FOLDER_ID   Drive folder where daily CSVs (date,metric,value) are uploaded
 *   ARCHIVE_FOLDER_ID Drive folder processed files move to
 *   Sheet "Master_KPI_Log" (date | metric | value) and "Anomalies" are created if missing.
 * Looker Studio connects to Master_KPI_Log and Anomalies for the executive view.
 */
const DROPS_FOLDER_ID = 'PUT_DAILY_DROPS_FOLDER_ID';
const ARCHIVE_FOLDER_ID = 'PUT_ARCHIVE_FOLDER_ID';
const WINDOW = 28;
const Z_THRESHOLD = 3;

function sheet_(name, header) {
  const ss = SpreadsheetApp.getActiveSpreadsheet();
  let sh = ss.getSheetByName(name);
  if (!sh) { sh = ss.insertSheet(name); sh.appendRow(header); }
  return sh;
}

function ingestDailyDrops() {
  const lock = LockService.getScriptLock();
  if (!lock.tryLock(30000)) return;
  try {
    const log = sheet_('Master_KPI_Log', ['date', 'metric', 'value']);
    const existing = {};
    const values = log.getDataRange().getValues();
    for (let i = 1; i < values.length; i++) {
      const d = Utilities.formatDate(new Date(values[i][0]), 'UTC', 'yyyy-MM-dd');
      existing[d + '|' + values[i][1]] = i + 1; // row number
    }
    const drops = DriveApp.getFolderById(DROPS_FOLDER_ID);
    const archive = DriveApp.getFolderById(ARCHIVE_FOLDER_ID);
    const files = drops.getFilesByType(MimeType.CSV);
    const append = [];
    while (files.hasNext()) {
      const f = files.next();
      const rows = Utilities.parseCsv(f.getBlob().getDataAsString());
      for (let i = 1; i < rows.length; i++) {
        const [d, metric, value] = rows[i];
        if (!d || !metric || isNaN(Number(value))) continue;
        const key = d + '|' + metric.trim();
        if (existing[key]) log.getRange(existing[key], 3).setValue(Number(value)); // idempotent replace
        else { append.push([d, metric.trim(), Number(value)]); existing[key] = -1; }
      }
      f.moveTo(archive);
    }
    if (append.length) log.getRange(log.getLastRow() + 1, 1, append.length, 3).setValues(append);
    flagAnomalies();
  } finally {
    lock.releaseLock();
  }
}

function flagAnomalies() {
  const data = sheet_('Master_KPI_Log', ['date', 'metric', 'value']).getDataRange().getValues().slice(1);
  const byMetric = {};
  data.forEach(([d, m, v]) => { (byMetric[m] = byMetric[m] || []).push([new Date(d), Number(v)]); });
  const out = [['date', 'metric', 'value', 'baseline', 'z', 'direction']];
  Object.keys(byMetric).forEach((m) => {
    const pts = byMetric[m].sort((a, b) => a[0] - b[0]);
    for (let i = WINDOW; i < pts.length; i++) {
      const hist = pts.slice(i - WINDOW, i).map((p) => p[1]);
      const mu = hist.reduce((a, b) => a + b, 0) / hist.length;
      const sd = Math.sqrt(hist.reduce((a, b) => a + (b - mu) * (b - mu), 0) / hist.length);
      if (!sd) continue;
      const z = (pts[i][1] - mu) / sd;
      if (Math.abs(z) >= Z_THRESHOLD) out.push([pts[i][0], m, pts[i][1], Math.round(mu * 100) / 100, Math.round(z * 100) / 100, z > 0 ? 'spike' : 'drop']);
    }
  });
  const sh = sheet_('Anomalies', out[0]);
  sh.clearContents();
  sh.getRange(1, 1, out.length, out[0].length).setValues(out);
}

function installTrigger() {
  ScriptApp.getProjectTriggers().forEach((t) => ScriptApp.deleteTrigger(t));
  ScriptApp.newTrigger('ingestDailyDrops').timeBased().everyDays(1).atHour(6).create();
}
