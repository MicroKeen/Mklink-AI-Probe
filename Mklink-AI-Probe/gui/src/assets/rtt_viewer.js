// Each embedded panel owns its renderer state and DOM queries. The standalone
// fallback keeps the historical mode key for integrations without panel IDs.
function createWaveformViewer(CONFIG, root) {
var nativeDocument = window.document;
var document = root ? new Proxy(nativeDocument, { get: function(target, key) {
  // Workbench capture controls can be docked above the grid or parked during
  // another panel's live session. Never resolve another viewer's duplicate IDs.
  var controls = CONFIG.captureControls;
  if (key === 'getElementById') return function(id) {
    var selector = '[id="' + id + '"]';
    return root.querySelector(selector) || controls?.querySelector(selector) || null;
  };
  if (key === 'querySelectorAll' && controls && !root.contains(controls)) return function(selector) {
    return Array.from(root.querySelectorAll(selector)).concat(Array.from(controls.querySelectorAll(selector)));
  };
  if (key === 'querySelector' || key === 'querySelectorAll') return root[key].bind(root);
  var value = Reflect.get(target, key, target);
  return typeof value === 'function' ? value.bind(target) : value;
} }) : nativeDocument;
var translations = window.__mklinkCreateViewerI18n && root ? window.__mklinkCreateViewerI18n(CONFIG, document) : null;
var t = translations ? translations.t : window.t;
var viewerKey = CONFIG.panelId || CONFIG.mode;
var signalSubset = null;
var signalSubsetOverride = false;
var configuredSignals = null;
var panelFrameIds = new Set();
var requestAnimationFrame = function(callback) {
  var id = window.requestAnimationFrame(function(time) { panelFrameIds.delete(id); callback(time); });
  panelFrameIds.add(id); return id;
};
var cancelAnimationFrame = function(id) {
  if (panelFrameIds.delete(id)) window.cancelAnimationFrame(id);
};
// ============================================================
// RingBuffer: Float64Array-based circular buffer (Task 7I)
// Replaces Array push/shift with O(1) head/tail pointer ops.
// Supports 50+ channels with zero GC pressure.
// ============================================================
function RingBuffer(capacity) {
  this.capacity = capacity;
  this.buffer = new Float64Array(capacity * 2); // [timestamp, value] pairs
  this.head = 0;
  this.tail = 0;
  this.count = 0;
  // Stats tracking (avoid re-scanning buffer)
  this._min = Infinity;
  this._max = -Infinity;
  this._sum = 0;
  this._count = 0;
  // Fixed-capacity monotonic deques keep exact finite extrema under overwrite.
  // Sequence IDs make eviction independent from physical ring wrap.
  this._nextSequence = 0;
  this._minValues = new Float64Array(capacity);
  this._minSequences = new Float64Array(capacity);
  this._minHead = 0;
  this._minCount = 0;
  this._maxValues = new Float64Array(capacity);
  this._maxSequences = new Float64Array(capacity);
  this._maxHead = 0;
  this._maxCount = 0;
}

RingBuffer.prototype.push = function(t, v) {
  var idx = this.head * 2;
  var sequence = this._nextSequence++;
  // If buffer is full, advance tail (overwrite oldest)
  if (this.count >= this.capacity) {
    // Subtract oldest from stats
    var oldIdx = this.tail * 2;
    var oldV = this.buffer[oldIdx + 1];
    if (Number.isFinite(oldV)) {
      this._sum -= oldV;
      this._count--;
    }
    var evictedSequence = sequence - this.capacity;
    while (this._minCount > 0 && this._minSequences[this._minHead] <= evictedSequence) {
      this._minHead = (this._minHead + 1) % this.capacity;
      this._minCount--;
    }
    while (this._maxCount > 0 && this._maxSequences[this._maxHead] <= evictedSequence) {
      this._maxHead = (this._maxHead + 1) % this.capacity;
      this._maxCount--;
    }
    this.tail = (this.tail + 1) % this.capacity;
  } else {
    this.count++;
  }
  this.buffer[idx] = t;
  this.buffer[idx + 1] = v;
  this.head = (this.head + 1) % this.capacity;

  // Update stats incrementally
  if (Number.isFinite(v)) {
    while (this._minCount > 0) {
      var minTail = (this._minHead + this._minCount - 1) % this.capacity;
      if (this._minValues[minTail] < v) break;
      this._minCount--;
    }
    var minInsert = (this._minHead + this._minCount) % this.capacity;
    this._minValues[minInsert] = v;
    this._minSequences[minInsert] = sequence;
    this._minCount++;

    while (this._maxCount > 0) {
      var maxTail = (this._maxHead + this._maxCount - 1) % this.capacity;
      if (this._maxValues[maxTail] > v) break;
      this._maxCount--;
    }
    var maxInsert = (this._maxHead + this._maxCount) % this.capacity;
    this._maxValues[maxInsert] = v;
    this._maxSequences[maxInsert] = sequence;
    this._maxCount++;

    this._sum += v;
    this._count++;
  }
  this._min = this._minCount > 0 ? this._minValues[this._minHead] : Infinity;
  this._max = this._maxCount > 0 ? this._maxValues[this._maxHead] : -Infinity;
};

RingBuffer.prototype.toArray = function() {
  var result = new Array(this.count);
  for (var i = 0; i < this.count; i++) {
    var idx = ((this.tail + i) % this.capacity) * 2;
    result[i] = { t: this.buffer[idx], y: this.buffer[idx + 1] };
  }
  return result;
};

RingBuffer.prototype.timeAt = function(logicalIndex) {
  if (logicalIndex < 0 || logicalIndex >= this.count) return NaN;
  var idx = ((this.tail + logicalIndex) % this.capacity) * 2;
  return this.buffer[idx];
};

RingBuffer.prototype.valueAt = function(logicalIndex) {
  if (logicalIndex < 0 || logicalIndex >= this.count) return NaN;
  var idx = ((this.tail + logicalIndex) % this.capacity) * 2;
  return this.buffer[idx + 1];
};

RingBuffer.prototype.lowerBoundTime = function(target) {
  var low = 0, high = this.count;
  while (low < high) {
    var middle = low + ((high - low) >> 1);
    if (this.timeAt(middle) < target) low = middle + 1;
    else high = middle;
  }
  return low;
};

RingBuffer.prototype.nearestSample = function(target) {
  if (this.count < 1 || !Number.isFinite(target)) return null;
  var after = this.lowerBoundTime(target);
  var selected;
  if (after <= 0) selected = 0;
  else if (after >= this.count) selected = this.count - 1;
  else {
    var before = after - 1;
    selected = target - this.timeAt(before) <= this.timeAt(after) - target
      ? before : after;
  }

  // Preserve the former linear scan's first-match behavior when logical
  // timestamps repeat, without walking backward through an arbitrary run.
  var selectedTime = this.timeAt(selected);
  selected = this.lowerBoundTime(selectedTime);
  return {
    index: selected,
    time: selectedTime,
    value: this.valueAt(selected),
    distance: Math.abs(selectedTime - target)
  };
};

RingBuffer.prototype.getRange = function(startIdx, endIdx) {
  var result = [];
  var len = Math.min(endIdx, this.count);
  for (var i = startIdx; i < len; i++) {
    var idx = ((this.tail + i) % this.capacity) * 2;
    result.push({ t: this.buffer[idx], y: this.buffer[idx + 1] });
  }
  return result;
};

RingBuffer.prototype.latest = function() {
  if (this.count === 0) return null;
  var idx = ((this.head - 1 + this.capacity) % this.capacity) * 2;
  return { t: this.buffer[idx], y: this.buffer[idx + 1] };
};

RingBuffer.prototype.oldest = function() {
  if (this.count === 0) return null;
  var idx = this.tail * 2;
  return { t: this.buffer[idx], y: this.buffer[idx + 1] };
};

RingBuffer.prototype.clear = function() {
  this.head = 0; this.tail = 0; this.count = 0;
  this._min = Infinity; this._max = -Infinity;
  this._sum = 0; this._count = 0;
  this._nextSequence = 0;
  this._minHead = 0; this._minCount = 0;
  this._maxHead = 0; this._maxCount = 0;
};

// ============================================================
// Constants
// ============================================================
var COLORS = [
  '#c96442','#3898ec','#b58a1b','#2d6a4f','#c084fc',
  '#fb923c','#2dd4bf','#f472b6','#a78bfa','#60a5fa',
  '#ef4444','#22c55e','#eab308','#06b6d4','#8b5cf6',
  '#f97316','#14b8a6','#ec4899','#6366f1','#84cc16',
  '#e11d48','#059669','#d97706','#0891b2','#7c3aed',
  '#ea580c','#0d9488','#db2777','#4f46e5','#65a30d',
  '#be123c','#047857','#b45309','#0e7490','#6d28d9',
  '#c2410c','#0f766e','#be185d','#4338ca','#4d7c0f',
  '#9f1239','#065f46','#92400e','#155e75','#5b21b6',
  '#9a3412','#115e59','#9d174d','#3730a0','#3f6212',
  '#881337','#064e3b','#78350f','#164e63','#4c1d95'
];
var GRID_COLOR = '#e8e6dc';
var TEXT_DIM = '#87867f';
var CHART_BG = '#faf9f5';
var CROSSHAIR_COLOR = 'rgba(20,20,19,0.35)';
function syncViewerTheme() {
  var css = getComputedStyle(document.body);
  GRID_COLOR = css.getPropertyValue('--chart-grid').trim() || '#e8e6dc';
  TEXT_DIM = css.getPropertyValue('--chart-text').trim() || '#87867f';
  CHART_BG = css.getPropertyValue('--chart-bg').trim() || '#faf9f5';
  CROSSHAIR_COLOR = css.getPropertyValue('--chart-crosshair').trim() || 'rgba(20,20,19,0.35)';
}
syncViewerTheme();
var MIN_POINTS = Number.isFinite(Number(CONFIG.minPoints)) ? Math.floor(Number(CONFIG.minPoints)) : 2;
var MAX_POINTS = CONFIG.maxPoints;
var MAX_BUFFER_POINTS = 1000000;
var MAX_CHANNELS = 64; // Support 50+ channels (Task 7I)
var RING_BUFFER_CAPACITY = MAX_POINTS; // Ring buffer capacity matches max points
var INITIAL_RING_BUFFER_CAPACITY = RING_BUFFER_CAPACITY;
var RING_BUFFER_BYTES_PER_POINT = 48;
var SUPERWATCH_MAIN_RING_CAPACITY = 2;

function waveformMainRingCapacity() {
  return IS_SUPERWATCH_MODE && !binaryDetailEnabled
    ? SUPERWATCH_MAIN_RING_CAPACITY
    : RING_BUFFER_CAPACITY;
}

// API path configuration (adapted for FastAPI backend)
var _dashType = CONFIG.mode.toLowerCase(); // 'superwatch' or 'vofa'
var API_BASE = CONFIG.apiBase || '';
var API_STREAM = API_BASE + '/api/dash/' + _dashType + '/stream';
var API_CTRL = API_BASE + '/api/dash/' + _dashType + '/';
var API_SW = API_BASE + '/api/dash/superwatch/';
var viewerAbortController = new AbortController();

function addViewerGlobalListener(target, type, listener) {
  target.addEventListener(type, function(event) {
    if (root && /^key/.test(type) && !root.contains(event.target) && !root.contains(nativeDocument.activeElement)) return;
    listener.call(this, event);
  }, { signal: viewerAbortController.signal });
}

addViewerGlobalListener(window, 'mklink-theme-change', function() {
  syncViewerTheme(); drawChart(); drawMinimap();
});

if (!root) {
  window.MAX_POINTS = MAX_POINTS;
  window.RING_BUFFER_CAPACITY = RING_BUFFER_CAPACITY;
}

// ============================================================
// State
// ============================================================
var FIELDS = {};
var initialChannelColors = {};
function channelDefaultColor(name, color) {
  if (!Object.prototype.hasOwnProperty.call(initialChannelColors, name)) initialChannelColors[name] = color;
  return initialChannelColors[name];
}
var hiddenChannelNames = {};
var FIELD_ORDER = [];
var fieldOrderDirty = true;
var workspaceFieldOrder = null;
function markFieldOrderDirty() { fieldOrderDirty = true; workspaceFieldOrder = null; }
function sortedFieldNames() {
  if (fieldOrderDirty) {
    FIELD_ORDER = Object.keys(FIELDS);
    FIELD_ORDER.sort();
    fieldOrderDirty = false;
  }
  return FIELD_ORDER;
}
var CHANNEL_METADATA = {};
var colorIdx = 0;
var paused = false;
// Replay owns this existing chart, while the shared acquisition may continue.
var replaySession = null;
var replayLiveChannels = [];
var replayLiveStatus = null;
var renderPaused = false;
var tStart = 0;
var rawLogLineCount = 0;
var vofaChannels = [];
var WATCH_COLUMNS = [
  { key: 'name', label: 'Name', width: 124, minWidth: 72, visible: true },
  { key: 'type', label: 'Type', width: 72, minWidth: 48, visible: true },
  { key: 'value', label: 'Value', width: 200, minWidth: 84, visible: true },
  { key: 'y', label: 'Y Axis', width: 178, minWidth: 92, visible: true },
  { key: 'unit', label: 'Unit', width: 56, minWidth: 44, visible: true }
];
var watchColumnState = {};
for (var wci = 0; wci < WATCH_COLUMNS.length; wci++) {
  watchColumnState[WATCH_COLUMNS[wci].key] = {
    width: WATCH_COLUMNS[wci].width,
    visible: WATCH_COLUMNS[wci].visible
  };
}
var watchColumnResize = null;
var watchColumnResizeAbortController = null;
var watchColumnResizeRafId = 0;

function parseNullableNumber(value) {
  if (value === null || value === undefined || value === '') return null;
  var n = Number(value);
  return Number.isFinite(n) ? n : null;
}

function normalizeThresholds(thresholds) {
  if (!thresholds) return null;
  var normalized = {
    warnLow: parseNullableNumber(thresholds.warnLow),
    warnHigh: parseNullableNumber(thresholds.warnHigh),
    alarmLow: parseNullableNumber(thresholds.alarmLow),
    alarmHigh: parseNullableNumber(thresholds.alarmHigh)
  };
  if (
    normalized.warnLow === null && normalized.warnHigh === null &&
    normalized.alarmLow === null && normalized.alarmHigh === null
  ) {
    return null;
  }
  return normalized;
}

function classifyWatchValue(meta, value) {
  if (!Number.isFinite(value)) return 'watch-val-ok';
  var thresholds = normalizeThresholds(meta.thresholds);
  if (thresholds) {
    if (
      (thresholds.alarmLow !== null && value < thresholds.alarmLow) ||
      (thresholds.alarmHigh !== null && value > thresholds.alarmHigh)
    ) {
      return 'watch-val-alarm';
    }
    if (
      (thresholds.warnLow !== null && value < thresholds.warnLow) ||
      (thresholds.warnHigh !== null && value > thresholds.warnHigh)
    ) {
      return 'watch-val-warn';
    }
    return 'watch-val-ok';
  }
  var range = meta.ringBuf._max - meta.ringBuf._min;
  if (range > 0) {
    var pos = (value - meta.ringBuf._min) / range;
    if (pos > 0.9 || pos < 0.1) return 'watch-val-alarm';
    if (pos > 0.8 || pos < 0.2) return 'watch-val-warn';
  }
  return 'watch-val-ok';
}

// Global Y-axis zoom (all channels together, like oscilloscope)
var globalYView = {
  zoom: 1,
  offset: 0,
  autoRange: true,
  manualMin: null,
  manualMax: null
};

// Per-channel Y-axis state (Ctrl+wheel for individual channel zoom)
var channelYState = {};  // { name: { zoom: 1, offset: 0, autoRange: true } }
var selectedChannel = null;  // Channel under mouse for Y-axis zoom
var splitChannelName = null;
var chartPanelLayout = null;
var watchWorkspace = CONFIG.mode === 'SuperWatch' ? window.__MKLINK_WATCH_WORKSPACE__ || null : null;
var sharedWorkspaceSnapshot = watchWorkspace;
var localPlotLayout = null;
var panelSignalStyles = {};
var panelStyleCache = Object.create(null);
function assignedPane(workspace, name) {
  return workspace.signals[name]?.pane || workspace.defaultGroup || workspace.panes[0].id;
}
function separatedReplayChannels() {
  return binaryChannelNames.filter(function(name) { return assignedPane(watchWorkspace, name) !== watchWorkspace.defaultGroup; })
    .map(function(name) { return [name, assignedPane(watchWorkspace, name)]; });
}
function replayGroups() {
  if (!replaySession) return [];
  return watchWorkspace.panes.map(function(pane) {
    var names = binaryChannelNames.filter(function(name) { return assignedPane(watchWorkspace, name) === pane.id; });
    names.sort(function(a, b) { return (watchWorkspace.signals[a]?.order ?? Infinity) - (watchWorkspace.signals[b]?.order ?? Infinity); });
    return {id: pane.id, name: pane.name, channels: names};
  });
}
function recordingWorkspace() {
  // A recording started during playback uses the backend's current live workspace.
  if (replaySession || !watchWorkspace) return;
  var layout = watchWorkspace;
  return {version: 2, defaultGroup: layout.defaultGroup, groups: layout.panes,
    signals: Object.fromEntries(Object.entries(layout.signals).map(function([name, style]) {
      return [name, {group: assignedPane(layout, name), order: style.order}];
    }))};
}
function dispatchWorkspaceEvent(event) {
  if (!replaySession && (!root || viewerKey === CONFIG.mode)) { window.dispatchEvent(event); return; }
  var next = JSON.parse(JSON.stringify(watchWorkspace || { version: 2, groups: [{ id: 'main', name: 'Main', height: 240 }], panes: [{ id: 'main', name: 'Main', height: 240 }], signals: {} }));
  var detail = event.detail;
  var defaultGroup = next.defaultGroup || next.panes[0].id;
  if (event.type === 'mklink:workspace-split') {
    if (replaySession) {
      var current = assignedPane(next, detail.path);
      if (current !== defaultGroup && !binaryChannelNames.some(function(name) { return name !== detail.path && assignedPane(next, name) === current; })) return;
      if (next.panes.length >= 128) throw new Error('Group limit reached');
    }
    var id = replaySession ? 'replay-' + binaryChannelNames.indexOf(detail.path) : 'plot-' + crypto.randomUUID();
    if (next.panes.some(function(p) { return p.id === id; })) id = 'plot-' + crypto.randomUUID();
    next.panes.push({ id: id, name: signalLabel(detail.path), height: 200, collapsed: false });
    next.signals[detail.path] = Object.assign({}, next.signals[detail.path], { pane: id });
  } else if (replaySession && event.type === 'mklink:replay-add') {
    next.panes.push({id: 'plot-' + crypto.randomUUID(), name: detail.label, height: 200});
  } else if (replaySession && event.type === 'mklink:replay-assign') {
    next.signals[detail.name].pane = detail.group;
  } else if (event.type === 'mklink:workspace-merge') {
    Object.keys(next.signals).forEach(function(name) { if (next.signals[name].pane === detail.group) next.signals[name].pane = defaultGroup; });
    next.panes = next.panes.filter(function(p) { return p.id !== detail.group || p.id === defaultGroup; });
  } else if (event.type === 'mklink:workspace-resize') next.panes = detail;
  else if (event.type === 'mklink:workspace-import') next = detail;
  if (replaySession) {
    next.groups = next.panes;
    Object.values(next.signals).forEach(function(style) { style.group = style.pane; });
    applyWorkspace(next);
    return;
  }
  var shared = sharedWorkspaceSnapshot || next;
  var signalPanes = Object.create(null), sourcePanes = Object.create(null);
  Object.keys(next.signals).forEach(function(name) {
    var base = assignedPane(shared, name), pane = assignedPane(next, name);
    if (pane !== base) { signalPanes[name] = pane; sourcePanes[name] = base; }
  });
  localPlotLayout = { panes: next.panes, signalPanes: signalPanes, sourcePanes: sourcePanes, sharedPaneIds: shared.panes.map(function(p) { return p.id; }) };
  setWorkspace(shared, true);
}
var workspaceY = Object.create(null);
var workspaceSignature = null;
function signalStyle(name) {
  var shared = watchWorkspace && watchWorkspace.signals && watchWorkspace.signals[name] || {};
  if (!panelSignalStyles[name]) return shared;
  return panelStyleCache[name] || (panelStyleCache[name] = Object.assign({}, shared, panelSignalStyles[name]));
}
function calculatedValue(name, raw) {
  var formula = signalStyle(name).formula;
  return formula && window.__mklinkSignalFormula ? window.__mklinkSignalFormula(formula)(raw) : raw;
}
function calculatedRange(name) {
  var field = FIELDS[name], low = Infinity, high = -Infinity;
  var envelope = getBinaryEnvelopeChannelRange(name);
  if (envelope && !field.isArraySnapshot) return envelope;
  var values = field.isArraySnapshot ? field.arrayValues || [] : null;
  var count = values ? values.length : field.ringBuf.count;
  for (var i = 0; i < count; i++) {
    var value = calculatedValue(name, values ? values[i] : field.ringBuf.valueAt(i));
    if (Number.isFinite(value)) { low = Math.min(low, value); high = Math.max(high, value); }
  }
  return {min: low, max: high};
}
function signalLabel(name) { return signalStyle(name).alias || name; }
function getChannelColor(name) {
  if (Object.prototype.hasOwnProperty.call(FIELDS, name)) return signalStyle(name).color || FIELDS[name].color;
  var saved = viewerPreferences && (viewerPreferences.channels || []).find(function(ch) { return ch.name === name; });
  if (saved) return signalStyle(name).color || saved.color;
}
function setWorkspace(value, local) {
  if (!IS_SUPERWATCH_MODE || !value || !Array.isArray(value.panes) || !value.panes.length) return;
  var previous = sharedWorkspaceSnapshot;
  if (!local) sharedWorkspaceSnapshot = value;
  if (replaySession) return; // Apply the latest live workspace when this recording closes.
  if (localPlotLayout) {
    value = JSON.parse(JSON.stringify(value));
    var layout = localPlotLayout;
    var paneIds = new Set(value.panes.map(function(p) { return p.id; }));
    var oldSharedIds = new Set(layout.sharedPaneIds || (previous?.panes || []).map(function(p) { return p.id; }));
    var localPanes = new Map(layout.panes.map(function(p) { return [p.id, p]; }));
    value.panes.forEach(function(p) { if (localPanes.has(p.id)) p.height = localPanes.get(p.id).height; });
    layout.panes.forEach(function(p) {
      if (!paneIds.has(p.id) && !oldSharedIds.has(p.id)) { value.panes.push(p); paneIds.add(p.id); }
    });
    var overrides = layout.signalPanes || {};
    Object.keys(overrides).forEach(function(name) {
      var base = assignedPane(value, name);
      var original = layout.sourcePanes?.[name] || (previous && assignedPane(previous, name));
      if (!paneIds.has(overrides[name]) || overrides[name] === base || (original && original !== base)) {
        delete overrides[name];
        if (layout.sourcePanes) delete layout.sourcePanes[name];
      } else {
        value.signals[name] = Object.assign({}, value.signals[name], { pane: overrides[name] });
      }
    });
  }
  applyWorkspace(value);
}
function applyWorkspace(value) {
  var signature=JSON.stringify(value);
  if (signature === workspaceSignature) return;
  workspaceSignature=signature;
  watchWorkspace = value;
  workspaceFieldOrder = null;
  panelStyleCache = Object.create(null);
  Object.keys(FIELDS).forEach(function(name) {
    if (/^#[0-9a-fA-F]{6}$/.test(signalStyle(name).color || '')) FIELDS[name].color = signalStyle(name).color;
  });
  workspaceY = Object.create(null);
  frozenSharedYRange = null;
  if (!replaySession) requestBinaryVisibleRangeAfterTimelineChange();
  if (replaySession && root) {
    if (chartLegend) delete chartLegend.dataset.signature;
    root.dispatchEvent(new CustomEvent('mklink:replay-panes', {detail: separatedReplayChannels()}));
  }
  var wrap=document.getElementById('chart-wrap');
  if (wrap) {
    var parent=wrap.parentElement;
    if (parent) parent.style.overflowY = value ? 'auto' : '';
    if (!value) {
      wrap.querySelectorAll('.workspace-divider,.workspace-merge').forEach(function(el) { el.remove(); });
      wrap.style.minHeight = '';
    }
  }
  if (chartLegend) delete chartLegend.dataset.signature;
  updateChartLegend(); drawChart();
}
function activeWorkspacePanes() {
  if (!IS_SUPERWATCH_MODE || !watchWorkspace) return null;
  var used=Object.create(null);
  Object.keys(FIELDS).forEach(function(name) {
    if (FIELDS[name].visible) used[signalStyle(name).pane || watchWorkspace.defaultGroup || watchWorkspace.panes[0].id]=true;
  });
  var active=watchWorkspace.panes.filter(function(p){return used[p.id];});
  return active.length ? active : [watchWorkspace.panes.find(function(p){return p.id===watchWorkspace.defaultGroup;}) || watchWorkspace.panes[0]];
}
function syncWorkspaceDividers(panels) {
  var host=document.getElementById('chart-wrap');
  if (!host) return;
  var controls=host.querySelectorAll('.workspace-divider');
  if (controls.length !== panels.length-1) {
    controls.forEach(function(el){el.remove();});
    panels.slice(0,-1).forEach(function(panel,index){
      var divider=document.createElement('div');
      divider.className='workspace-divider';divider.setAttribute('role','separator');
      divider.setAttribute('aria-label','Resize plot '+(index+1));divider.setAttribute('aria-orientation','horizontal');divider.tabIndex=0;
      function resizeBy(delta) {
        var panes=watchWorkspace.panes.map(function(p){return Object.assign({},p);});
        var active=chartPanelLayout.panes;
        var first=panes.find(function(p){return p.id===active[index].id;});
        var second=panes.find(function(p){return p.id===active[index+1].id;});
        var total=first.height+second.height;
        first.height=Math.max(100,Math.min(total-100,first.height+delta));
        second.height=total-first.height;
        dispatchWorkspaceEvent(new CustomEvent('mklink:workspace-resize',{detail:panes}));
      }
      divider.addEventListener('keydown',function(e){if(e.key==='ArrowUp'||e.key==='ArrowDown'){e.preventDefault();resizeBy(e.key==='ArrowUp'?-20:20);}});
      divider.addEventListener('mousedown',function(e){
        e.preventDefault();var start=e.clientY;
        var onUp=function(end){resizeBy(end.clientY-start);window.removeEventListener('mouseup',onUp);};
        window.addEventListener('mouseup',onUp,{once:true,signal:viewerAbortController.signal});
      });
      host.appendChild(divider);
    });
    controls=host.querySelectorAll('.workspace-divider');
  }
  controls.forEach(function(el,index){el.style.top=(panels[index].top+panels[index].height+8)+'px';});
  var mergeButtons = Array.from(host.querySelectorAll('.workspace-merge'));
  mergeButtons.forEach(function(el){if (!panels.some(function(p){return p.id === el.dataset.group;})) el.remove();});
  panels.forEach(function(panel) {
    if (panel.id === (watchWorkspace.defaultGroup || watchWorkspace.panes[0].id)) return;
    var button = mergeButtons.find(function(el){return el.dataset.group === panel.id;}) || document.createElement('button');
    button.dataset.group = panel.id;
    button.className = 'workspace-merge'; button.type = 'button';
    button.textContent = t('merge_channel'); button.title = t('merge_channel_tip');
    button.setAttribute('aria-label', t('merge_channel_tip') + ': ' + panel.name);
    button.style.top = (panel.top + 2) + 'px';
    button.onclick = function() { dispatchWorkspaceEvent(new CustomEvent('mklink:workspace-merge', {detail: {group: panel.id}})); };
    if (!button.parentNode) host.appendChild(button);
  });
}
function panelForSignal(name) {
  var panes = chartPanelLayout && chartPanelLayout.panes;
  if (!panes) return null;
  return panes.find(function(p) { return p.id === (signalStyle(name).pane || watchWorkspace.defaultGroup); }) || panes[0];
}
function workspaceRange(panel) {
  if (workspaceY[panel.id]) return workspaceY[panel.id];
  var low=Infinity, high=-Infinity;
  Object.keys(FIELDS).forEach(function(name) {
    if (!FIELDS[name].visible || panelForSignal(name).id !== panel.id) return;
    var range=getChannelYRange(name);
    if (range) { low=Math.min(low,range.yMin); high=Math.max(high,range.yMax); }
  });
  return Number.isFinite(low) ? {yMin:low,yMax:high} : {yMin:-1,yMax:1};
}

// Timeline navigation (Task 5I)
var DEFAULT_TIMELINE_ZOOM = CONFIG.mode === 'SuperWatch' ? 2 : 1;
var DEFAULT_TIMELINE_OFFSET = CONFIG.mode === 'SuperWatch' ? 1 : 0;
var MAX_TIMELINE_ZOOM = CONFIG.mode === 'SuperWatch' ? 10000 : 100;
var superwatchTimelineSpan = null;
var superwatchTimelineUserAdjusted = false;
var superwatchDefaultTimelineSpan = null;
var superwatchTimelineCapturePending = false;
var superwatchTimelineLag = 0;
var timelineView = {
  zoom: DEFAULT_TIMELINE_ZOOM,        // 1 = show all data, >1 = zoomed in
  offset: DEFAULT_TIMELINE_OFFSET,    // 0..1 fractional offset into data range
  dragging: false,
  dragStartX: 0,
  dragStartOffset: 0
};

function resetTimelineView() {
  timelineView.zoom = DEFAULT_TIMELINE_ZOOM;
  timelineView.offset = DEFAULT_TIMELINE_OFFSET;
  if (IS_SUPERWATCH_MODE) {
    superwatchTimelineSpan = superwatchDefaultTimelineSpan;
    superwatchTimelineUserAdjusted = false;
    superwatchTimelineLag = 0;
  }
}

// Hover probe: click to activate vertical crosshair + tooltip
var hoverProbe = { active: false, mx: 0, my: 0 };

// Space-held state for hand-tool panning
var spaceHeld = false;

// Measurement cursors (Task 5I)
var draggingTrigger = false;
var draggingTriggerPanel = null;
var probeDownPos = null;
var focusedCurve = '', curvePick = null;
function curveRank(name) { return name === focusedCurve ? 2 : Number(!!signalStyle(name).emphasis); }
function pickStroke(ctx, name, top, height) {
  if (!curvePick || curvePick.y < top || curvePick.y > top + height) return;
  var m = ctx.getTransform();
  ctx.lineWidth = 10;
  if (ctx.isPointInStroke(curvePick.x * m.a + m.e, curvePick.y * m.d + m.f)) curvePick.name = name;
}
function drawCurvePoint(ctx, name, x, y, size, top, height) {
  ctx.fillRect(x-size/2,y-size/2,size,size);
  if (curvePick && curvePick.y >= top && curvePick.y <= top+height && Math.hypot(curvePick.x-x,curvePick.y-y) <= 6) curvePick.name = name;
}
var cursorState = {
  enabled: false,
  a: null,    // { t: timestamp } or null
  b: null,    // { t: timestamp } or null
  levels: new Map(),
  levelPanel: null,
  dragging: null,
  mode: 'time',    // 'time' or 'value'
};
var cursorReadout = document.getElementById('cursor-readout');
var cursorMeasurePanel = document.getElementById('cursor-measure-panel');

// Watch panel state (Task 6I)
var watchPanel = document.getElementById('watch-panel');
var watchCollapsed = false;

// -- trigger state --
var triggerSettings = {
  enabled: false, source: '', edge: 'rising', level: 0,
  mode: 'auto', preTriggerSamples: 1000, state: 'idle'
};
var preTriggerBuffer = [];
var postTriggerRemaining = 0;
var autoTimeout = null;
var triggerRearmTimer = null;
var lastTriggerValue = null;
var triggerCaptureData = {};
var singleTriggerCaptureFrozen = false;

// Batch read optimization state (Task 7I)
var batchReadPending = false;
var batchReadChannels = [];

// ============================================================
// Canvas setup
// ============================================================
var canvas = document.getElementById('chart');
var ctx = canvas.getContext('2d');
var tooltip = document.getElementById('tooltip');
var wrap = document.getElementById('chart-wrap');
var xAxisHit = document.getElementById('x-axis-hit');
var yAxisHit = document.getElementById('y-axis-hit');
var chartLegend = document.getElementById('chart-legend');
var chartLegendToggle = document.getElementById('chart-legend-toggle');
var splitPanelControl = document.getElementById('split-panel-control');
var splitPanelName = document.getElementById('split-panel-name');
var splitPanelMerge = document.getElementById('split-panel-merge');
var chartLegendVisible = false;

function updateTimelineInteractionUI() {
  if (!IS_SUPERWATCH_MODE) return;
  if (xAxisHit) {
    var titleKey = collectionState === 'running' ? 'x_axis_live_tip' : 'x_axis_tip';
    xAxisHit.classList.remove('is-live-locked');
    xAxisHit.dataset.i18nTitle = titleKey;
    xAxisHit.title = t(titleKey);
  }
  var minimapWrap = document.getElementById('minimap-wrap');
  if (minimapWrap) minimapWrap.classList.remove('is-live-locked');
}

function setChartLegendVisible(visible) {
  chartLegendVisible = !!visible;
  if (chartLegend) {
    chartLegend.classList.toggle('is-visible', chartLegendVisible);
    chartLegend.setAttribute('aria-hidden', chartLegendVisible ? 'false' : 'true');
  }
  if (chartLegendToggle) {
    var titleKey = chartLegendVisible ? 'hide_channel_legend_tip' : 'show_channel_legend_tip';
    var title = t(titleKey);
    chartLegendToggle.setAttribute('aria-expanded', chartLegendVisible ? 'true' : 'false');
    chartLegendToggle.dataset.i18nTitle = titleKey;
    chartLegendToggle.title = title;
    chartLegendToggle.setAttribute('aria-label', title);
  }
}

function hideChartLegend() { setChartLegendVisible(false); }
function showChartLegend() { setChartLegendVisible(true); }
function revealChartLegendAfterAction() { showChartLegend(); }

function chartFieldOrder() {
  if (!IS_SUPERWATCH_MODE || !watchWorkspace) return sortedFieldNames();
  if (!workspaceFieldOrder) {
    // Match the visible plot stack. A stable sort retains the sidebar's channel
    // order for signals that have never been dragged to an explicit position.
    var panes = new Map(watchWorkspace.panes.map(function(pane, i) { return [pane.id, i]; }));
    var names = new Set(binaryChannelNames || []);
    Object.keys(FIELDS).forEach(function(name) { names.add(name); });
    workspaceFieldOrder = Array.from(names).filter(function(name) { return Object.hasOwn(FIELDS, name); });
    workspaceFieldOrder.sort(function(a,b) {
      return (panes.get(assignedPane(watchWorkspace,a)) ?? 0) - (panes.get(assignedPane(watchWorkspace,b)) ?? 0)
        || (signalStyle(a).order ?? Infinity) - (signalStyle(b).order ?? Infinity);
    });
  }
  return workspaceFieldOrder;
}

function visibleChartChannelNames(includeHidden) {
  return chartFieldOrder().filter(function(name) {
    return (includeHidden || FIELDS[name].visible) && CHANNEL_METADATA[name]?.source !== 'struct';
  });
}

function updateChartLegend() {
  if (!chartLegend) return;
  if (focusedCurve && !FIELDS[focusedCurve]?.visible) {
    focusedCurve = '';
    canvas.dataset.focusedCurve = '';
  }
  var names = visibleChartChannelNames(true);
  var signature = (IS_SUPERWATCH_MODE ? 'superwatch:' : 'vofa:') + splitChannelName + ':' + focusedCurve + ':' + names.map(function(name) { return name + ':' + FIELDS[name].visible + ':' + signalLabel(name) + ':' + (signalStyle(name).color || FIELDS[name].color); }).join('|');
  if (chartLegend.dataset.signature === signature) return;
  chartLegend.dataset.signature = signature;
  chartLegend.textContent = '';
  var hasLegend = IS_BINARY_WAVEFORM_MODE && names.length > 0;
  if (chartLegendToggle) chartLegendToggle.hidden = !hasLegend;
  if (!hasLegend) {
    setChartLegendVisible(false);
    return;
  }
  for (var i = 0; i < names.length; i++) {
    var name = names[i];
    var meta = FIELDS[name];
    var row = document.createElement('div');
    row.className = 'chart-legend-row' + (name === splitChannelName ? ' is-split' : '');
    var swatch = document.createElement('span');
    swatch.className = 'chart-legend-swatch';
    swatch.style.background = signalStyle(name).color || meta.color;
    var label = document.createElement('span');
    label.className = 'chart-legend-name';
    label.textContent = signalLabel(name); label.title = name; if (curveRank(name)) label.style.fontWeight = 'bold';
    var eye = document.createElement('button');
    eye.type = 'button'; eye.className = 'chart-legend-eye'; eye.dataset.channel = name;
    eye.setAttribute('aria-pressed', String(meta.visible));
    eye.title = (document.documentElement.lang === 'en' ? (meta.visible ? 'Hide ' : 'Show ') : (meta.visible ? '隐藏 ' : '显示 ')) + name;
    eye.setAttribute('aria-label', eye.title);
    // Match the Lucide Eye/EyeOff used by the variable catalog (ISC license).
    eye.innerHTML = '<svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">' + (meta.visible
      ? '<path d="M2.062 12.348a1 1 0 0 1 0-.696 10.75 10.75 0 0 1 19.876 0 1 1 0 0 1 0 .696 10.75 10.75 0 0 1-19.876 0"/><circle cx="12" cy="12" r="3"/>'
      : '<path d="M10.733 5.076a10.744 10.744 0 0 1 11.205 6.575 1 1 0 0 1 0 .696 10.747 10.747 0 0 1-1.444 2.49"/><path d="M14.084 14.158a3 3 0 0 1-4.242-4.242"/><path d="M17.479 17.499a10.75 10.75 0 0 1-15.417-5.151 1 1 0 0 1 0-.696 10.75 10.75 0 0 1 4.446-5.143"/><path d="m2 2 20 20"/>') + '</svg>';
    row.appendChild(eye);
    row.appendChild(swatch);
    row.appendChild(label);
    if (IS_SUPERWATCH_MODE) {
      var action = document.createElement('button');
      action.type = 'button';
      action.className = 'chart-legend-action';
      action.dataset.channel = name;
      var separate = name === splitChannelName || (replaySession && watchWorkspace && assignedPane(watchWorkspace, name) !== watchWorkspace.defaultGroup);
      action.dataset.i18n = separate ? 'merge_channel' : 'split_channel';
      action.dataset.i18nTitle = separate ? 'merge_channel_tip' : 'split_channel_tip';
      action.textContent = t(action.dataset.i18n);
      action.title = t(action.dataset.i18nTitle);
      action.setAttribute('aria-label', action.title);
      row.appendChild(action);
    }
    chartLegend.appendChild(row);
  }
  setChartLegendVisible(chartLegendVisible);
}

function updateSplitPanelControl(active, dividerY) {
  if (!splitPanelControl) return;
  var visible = !!active && !!splitChannelName;
  splitPanelControl.hidden = !visible;
  if (!visible) return;
  if (splitPanelName) splitPanelName.textContent = splitChannelName;
  if (Number.isFinite(dividerY)) splitPanelControl.style.top = Math.round(dividerY) + 'px';
  if (splitPanelMerge) {
    splitPanelMerge.title = t('merge_channel_tip');
    splitPanelMerge.setAttribute('aria-label', t('merge_channel_tip') + ': ' + splitChannelName);
  }
}

function setSplitChannel(name) {
  if (!IS_SUPERWATCH_MODE || !FIELDS[name] || !FIELDS[name].visible) return false;
  if (watchWorkspace) {
    if (replaySession && assignedPane(watchWorkspace, name) !== watchWorkspace.defaultGroup) {
      dispatchWorkspaceEvent(new CustomEvent('mklink:replay-assign', {detail: {name: name, group: watchWorkspace.defaultGroup}}));
      return true;
    }
    dispatchWorkspaceEvent(new CustomEvent('mklink:workspace-split', {detail: {path: name}}));
    return true;
  }
  var names = visibleChartChannelNames();
  if (names.length < 2) return false;
  splitChannelName = (splitChannelName === name) ? null : name;
  updateChartLegend();
  revealChartLegendAfterAction();
  drawChart();
  drawMinimap();
  return true;
}

function clearSplitChannel() {
  if (splitChannelName === null) return;
  splitChannelName = null;
  updateSplitPanelControl(false);
  updateChartLegend();
  revealChartLegendAfterAction();
  drawChart();
  drawMinimap();
}

if (splitPanelMerge) {
  splitPanelMerge.addEventListener('click', function(e) {
    e.preventDefault();
    e.stopPropagation();
    clearSplitChannel();
  }, { signal: viewerAbortController.signal });
}

if (chartLegend) {
  chartLegend.addEventListener('click', function(e) {
    var target = e.target;
    if (!target || !target.closest) return;
    var eye = target.closest('.chart-legend-eye');
    if (eye) {
      e.preventDefault(); e.stopPropagation();
      var name = eye.dataset.channel, visible = !FIELDS[name].visible;
      setChannelVisible(name, visible);
      return;
    }
    var action = target.closest('.chart-legend-action');
    if (!action) return;
    e.preventDefault();
    e.stopPropagation();
    setSplitChannel(action.dataset.channel || '');
  }, { signal: viewerAbortController.signal });
}

if (chartLegendToggle) {
  chartLegendToggle.addEventListener('click', function() {
    if (chartLegendVisible) hideChartLegend();
    else showChartLegend();
  }, { signal: viewerAbortController.signal });
}

// Assigning canvas.width or height also clears the backing store when the
// value is unchanged. Reuse both plot surfaces across incoming frames.
function fitCanvas(surface, context, container) {
  var r = container.getBoundingClientRect();
  var w = r.width || container.clientWidth;
  var h = r.height || container.clientHeight;
  if (!Number.isFinite(w) || !Number.isFinite(h) || w <= 0 || h <= 0) return false;
  var dpr = window.devicePixelRatio || 1;
  var width = Math.max(1, Math.round(w * dpr));
  var height = Math.max(1, Math.round(h * dpr));
  if (surface.width !== width) surface.width = width;
  if (surface.height !== height) surface.height = height;
  // CSSOM can round fractional px values. Cache the measured size, not its serialization.
  var last = canvasSizes.get(surface);
  if (!last || last.w !== w) surface.style.width = w + 'px';
  if (!last || last.h !== h) surface.style.height = h + 'px';
  if (!last || last.w !== w || last.h !== h) canvasSizes.set(surface, { w: w, h: h });
  context.setTransform(dpr, 0, 0, dpr, 0, 0);
  return true;
}
var canvasSizes = new WeakMap();
function resize() {
  return fitCanvas(canvas, ctx, wrap);
}
addViewerGlobalListener(window, 'resize', function() { resize(); drawChart(); });
resize();

// Minimap canvas setup
var minimapCanvas = document.getElementById('minimap-canvas');
var minimapCtx = minimapCanvas.getContext('2d');

function resizeMinimap() {
  return fitCanvas(minimapCanvas, minimapCtx, document.getElementById('minimap-wrap'));
}

// Auto-resize when panel toggles
var debugMain = document.getElementById('debug-main');
var viewerResizeObserver = new ResizeObserver(function() { resize(); resizeMinimap(); drawChart(); });
viewerResizeObserver.observe(debugMain);
document.getElementById('raw-log-panel')?.addEventListener('transitionend', function(e) {
  if (e.propertyName === 'height') { resize(); drawChart(); }
});

// ============================================================
// SSE connection
// ============================================================
function sseOnMessage(e) {
  try {
    var data = JSON.parse(e.data);
    if (data.event && !data._event) data._event = data.event;
    if (data._event === 'shutdown') {
      es.close();
      document.getElementById('shutdown-overlay').classList.add('visible');
      document.getElementById('conn-status').textContent = t('stopped');
      document.getElementById('conn-status').className = 'badge badge-warn';
      return;
    }
    if (data._event === 'state_change') {
      updateCollectionUI(data.state);
      return;
    }
    if (data._event === 'status') {
      syncDashboardStatus(data);
      return;
    }
    if (data._event === 'interval_change') {
      syncIntervalFromServer(data.interval);
      return;
    }
    if (data._event === 'channel_metadata') {
      applyChannelMetadata(data.channels || {});
      return;
    }
    if (data._event === 'error') {
      showControlError(data.message);
      return;
    }
    processPoint(data);
  } catch(_){}
}
function sseOnError() {
  if (es.readyState === EventSource.CLOSED) {
    document.getElementById('conn-status').textContent = t('stopped');
    document.getElementById('conn-status').className = 'badge badge-warn';
  } else {
    document.getElementById('conn-status').textContent = t('reconnecting');
    document.getElementById('conn-status').className = 'badge badge-warn';
  }
}
function sseOnOpen() {
  document.getElementById('conn-status').textContent = t('live');
  document.getElementById('conn-status').className = 'badge badge-ok';
  swTimeOrigin = null;
  for (var k in FIELDS) { if (FIELDS[k] && FIELDS[k].ringBuf) FIELDS[k].ringBuf.clear(); }
}
var es = (CONFIG.mode === 'VOFA' || CONFIG.mode === 'SuperWatch') ? null : new EventSource(API_STREAM);
if (es) {
  es.onmessage = sseOnMessage;
  es.onerror = sseOnError;
  es.onopen = sseOnOpen;
}

// ============================================================
// Collection control (Start/Pause/Stop + Interval)
// ============================================================
var IS_VOFA_MODE = CONFIG.mode === 'VOFA';
var IS_SUPERWATCH_MODE = CONFIG.mode === 'SuperWatch';
var SUPERWATCH_MIN_INTERVAL = 0.000001;
var IS_BINARY_WAVEFORM_MODE = IS_VOFA_MODE || IS_SUPERWATCH_MODE;
var collectionState = 'stopped';
var acquisitionState = 'stopped';
var currentInterval = IS_SUPERWATCH_MODE ? 0.001 : 0;
var fastestActive = false;
var intervalInput = document.getElementById('interval-input');
var intervalError = document.getElementById('interval-error');
function setIntervalError(invalid) {
  intervalError.hidden = !invalid;
  intervalInput.setAttribute('aria-invalid', String(invalid));
  if (invalid) {
    if (IS_SUPERWATCH_MODE) intervalError.setAttribute('data-i18n', 'superwatch_interval_invalid');
    intervalError.textContent = IS_SUPERWATCH_MODE ? t('superwatch_interval_invalid') : 'Interval must be between 0 and 60 seconds';
  }
}
var intervalDirty = false;
var intervalUpdatePending = false;
var restoredInterval = null;
var estimatedInterval = 0;
var estimatedRate = 0;
var timeUnit = 'ms';
// Initialize UI to stopped state
updateCollectionUI('stopped');

function syncIntervalFromServer(value) {
  var normalized = Number(value);
  if (!Number.isFinite(normalized) || normalized <= 0 || normalized > 60) return;
  currentInterval = normalized;
  updateSampleTimingStatus();
  if (CONFIG.workbenchCapture && !intervalUpdatePending) {
    var value = CONFIG.workbenchCapture.intervalDraft ?? String(normalized);
    if (value !== intervalInput.value) intervalInput.value = value;
  } else if (!intervalDirty && !intervalUpdatePending) {
    intervalInput.value = String(normalized);
  }
}

intervalInput.addEventListener('input', function() {
  intervalDirty = true;
  if (CONFIG.workbenchCapture) CONFIG.workbenchCapture.intervalDraft = intervalInput.value;
  var value = intervalInput.valueAsNumber;
  if (Number.isFinite(value) && value >= (IS_SUPERWATCH_MODE ? SUPERWATCH_MIN_INTERVAL : 0) && value <= 60) setIntervalError(false);
});

// Hide interval controls in RTT mode (data rate is firmware-controlled)
if (!IS_VOFA_MODE && !IS_SUPERWATCH_MODE) {
  var ig = document.getElementById('interval-group');
  if (ig) ig.style.display = 'none';
}
function updateSampleRateBadge(interval, rate, allowIntervalEstimate) {
  if (Number.isFinite(Number(interval)) && Number(interval) > 0) {
    estimatedInterval = Number(interval);
  }
  var hasReportedRate = Number.isFinite(Number(rate)) && Number(rate) >= 0;
  if (hasReportedRate) {
    estimatedRate = Number(rate);
  } else if (allowIntervalEstimate !== false && estimatedInterval > 0) {
    estimatedRate = 1 / estimatedInterval;
  }
  var badge = document.getElementById('sample-rate-badge');
  if (!badge) return;
  if (estimatedRate > 0 || (allowIntervalEstimate === false && hasReportedRate)) {
    badge.textContent = estimatedRate.toFixed(2) + ' Hz';
  } else {
    badge.textContent = '-- Hz';
  }
}

function normalizeVofaChannels(channels) {
  if (!Array.isArray(channels)) return [];
  var out = [];
  for (var i = 0; i < channels.length; i++) {
    var ch = channels[i] || {};
    var addr = ch.addr !== undefined ? ch.addr : ch.address;
    if (addr === undefined || addr === null || addr === '') continue;
    out.push({
      name: ch.name || String(addr),
      addr: addr,
      type: ch.type || 'float',
      size: ch.size || 4
    });
  }
  return out;
}

function notifyVofaChannels() {
  if (!IS_VOFA_MODE || typeof window === 'undefined' || typeof CustomEvent === 'undefined') return;
  window.dispatchEvent(new CustomEvent('mklink:vofa-channels', {
    detail: vofaChannels.slice()
  }));
}

function notifyVofaStreamState(state) {
  if (!IS_BINARY_WAVEFORM_MODE || typeof window === 'undefined' || typeof CustomEvent === 'undefined') return;
  window.dispatchEvent(new CustomEvent('mklink:vofa-stream-state', { detail: state }));
}

function apiErrorMessage(payload, status) {
  if (CONFIG.requestError) return CONFIG.requestError(payload, status, CONFIG.mode);
  if (payload && payload.detail) {
    if (typeof payload.detail === 'string') return payload.detail;
    if (payload.detail.code === 'PROBE_BUSY') {
      var owner = String(payload.detail.conflict_owner || '').split(':').pop();
      var label = { rtt: 'RTT View', superwatch: 'SuperWatch', systemview: 'RTOS Trace', vofa: 'VOFA+' }[owner] || owner;
      return CONFIG.lang === 'en' ? 'Stop ' + label + ' before starting this feature.' : '请先停止 ' + label + '，再启动此功能。';
    }
    try { return JSON.stringify(payload.detail); } catch (_) {}
  }
  if (payload && payload.error) return String(payload.error);
  return 'Request failed' + (status ? ' (' + status + ')' : '');
}

var controlErrorUntil = 0;
var controlError = '';
var displayedFailure = '';
var failureText = '';

function renderFailure() {
  var raw = controlError || acquisitionError || lastBinaryHealth?.error || '';
  if (displayedFailure !== raw) {
    displayedFailure = raw;
    failureText = CONFIG.displayError ? CONFIG.displayError(raw) : String(raw);
    var notice = document.getElementById('capture-error');
    if (notice) {
      var codeIndex = failureText.search(/【(?:故障码|Code) /);
      notice.textContent = codeIndex < 0 ? failureText : failureText.slice(0, codeIndex);
      if (codeIndex >= 0) {
        var code = document.createElement('span');
        code.textContent = failureText.slice(codeIndex);
        notice.appendChild(code);
      }
      notice.hidden = !failureText;
    }
  }
}

function showControlError(message) {
  var connStatus = document.getElementById('conn-status');
  if (!connStatus) return;
  controlErrorUntil = Date.now() + 10000;
  controlError = message || t('error');
  renderFailure();
  connStatus.textContent = t('error');
  connStatus.title = failureText;
  connStatus.className = 'badge badge-err';
}

function superwatchErrorMessage(message, name) {
  var text = String(message || '');
  if (/Cannot resolve/i.test(text) && /outside SRAM|not found/i.test(text)) {
    return '无法监视“' + String(name || '') + '”：符号不存在或地址不在 SRAM 范围内。';
  }
  return '添加变量失败：' + (text || '未知错误');
}

function syncDashboardStatus(d) {
  if (!d) return;
  replayLiveStatus = d;
  if (replaySession) return;
  if (Object.prototype.hasOwnProperty.call(d, 'error')) {
    if (d.error && d.error !== acquisitionError) controlErrorUntil = 0;
    acquisitionError = d.error || '';
  }
  if (IS_SUPERWATCH_MODE && Array.isArray(d.write_events)) {
    superwatchWriteEvents = d.write_events.slice(-128);
    superwatchWriteEvents.forEach(function(event) {
      if (event.event_id > superwatchLastWriteEvent) {
        appendRawLogLine(JSON.stringify(Object.assign({event: 'write'}, event)));
        superwatchLastWriteEvent = event.event_id;
      }
    });
    canvas.dataset.writeEventCount = String(superwatchWriteEvents.length);
  }
  if (IS_VOFA_MODE && Array.isArray(d.channels)) {
    vofaChannels = normalizeVofaChannels(d.channels);
    notifyVofaChannels();
  }
  var nextState = d.state;
  if (!nextState && d.running !== undefined) nextState = d.running ? 'running' : 'stopped';
  if (nextState) acquisitionState = nextState;
  if (IS_SUPERWATCH_MODE && typeof d.fastest === 'boolean') fastestActive = d.fastest;
  if ((nextState === 'running' || nextState === 'paused') && restoredInterval !== null) {
    // A live shared acquisition owns its interval; opening a view must not change it.
    restoredInterval = null;
    intervalDirty = false;
  }
  // A shared stop ends this display pause too; the next shared start must be visible.
  if (nextState === 'stopped') {
    renderPaused = false;
    if (CONFIG.workbenchCapture) CONFIG.workbenchCapture.stopped(viewerKey);
  } else if (nextState === 'running' && CONFIG.workbenchCapture?.paused()) {
    renderPaused = true;
  }
  if (IS_BINARY_WAVEFORM_MODE && renderPaused && nextState === 'running') {
    nextState = 'paused';
  }
  if (!nextState && d.running !== undefined) {
    nextState = d.running ? (renderPaused ? 'paused' : 'running') : 'stopped';
  }
  updateCollectionUI(nextState || 'stopped');
  renderBinaryHealth();
  if (IS_VOFA_MODE) updateSampleRateBadge(d.interval, d.actual_rate, false);
  else if (IS_SUPERWATCH_MODE && Number.isFinite(Number(d.actual_rate))) {
    var actualRate = Number(d.actual_rate);
    updateSampleRateBadge(actualRate > 0 ? 1 / actualRate : undefined, actualRate, false);
  } else if (!IS_SUPERWATCH_MODE) {
    updateSampleRateBadge(d.estimated_interval, d.estimated_rate, true);
  }
  if (d.channel_metadata !== undefined) applyChannelMetadata(d.channel_metadata);
  if (d.interval !== undefined && d.interval > 0) {
    syncIntervalFromServer(d.interval);
  }
}

function updateCollectionUI(state) {
  if (replaySession) { updateReplayControls(); return; }
  var previousState = collectionState;
  collectionState = state;
  var btnStart = document.getElementById('btn-start');
  var btnPause = document.getElementById('btn-pause');
  var btnStop = document.getElementById('btn-stop');
  var badge = document.getElementById('collection-status-badge');
  var connStatus = document.getElementById('conn-status');

  var btnFastest = document.getElementById('btn-fastest');
  if (state === 'stopped') fastestActive = false;
  btnStart.classList.toggle('active', state === 'running' && !fastestActive);
  if (btnFastest) {
    btnFastest.disabled = state !== 'stopped' || CONFIG.deviceConnected === false;
    btnFastest.classList.toggle('active', fastestActive);
  }
  btnPause.classList.toggle('active', state === 'paused');
  var pauseLabel = state === 'paused' ? 'resume' : 'pause';
  if (CONFIG.workbenchCapture) pauseLabel += '_display';
  btnPause.setAttribute('data-i18n', pauseLabel);
  btnPause.textContent = t(pauseLabel);

  btnStart.disabled = (state === 'running') || (state === 'paused' && !!CONFIG.workbenchCapture) || (typeof CONFIG !== 'undefined' && CONFIG.deviceConnected === false);
  if (CONFIG.workbenchCapture) btnPause.title = CONFIG.lang === 'en'
    ? 'Pause or resume all live plots. Sampling continues.'
    : '暂停或继续全部实时波形显示，采样不中断。';
  btnPause.disabled = (state === 'stopped');
  btnStop.disabled = (state === 'stopped');

  var interrupted = IS_SUPERWATCH_MODE && state === 'running' && replayLiveStatus?.target_read_interrupted === true;
  if (controlError && Date.now() >= controlErrorUntil) {
    controlError = '';
    controlErrorUntil = 0;
    connStatus.title = '';
    renderFailure();
  }
  var label = interrupted ? 'target_read_interrupted' : state;
  badge.setAttribute('data-i18n', label);
  badge.textContent = t(label) || (state.charAt(0).toUpperCase() + state.slice(1));
  badge.className = interrupted ? 'status-waiting' : 'status-' + state;

  if (state === 'running') {
    if (IS_SUPERWATCH_MODE && previousState !== 'running') {
      if (paused) discardPausedBinarySnapshot();
      // Continue with the user's time scale, following the newest samples.
      superwatchTimelineLag = 0;
      timelineView.offset = 1;
    }
    clearFrozenView();
    if (Date.now() >= controlErrorUntil) {
      connStatus.textContent = t('live');
      connStatus.className = 'badge badge-ok';
    }
    paused = false;
  } else if (state === 'paused') {
    if (!paused) freezeRenderedView();
    renderGeneration++;
    updatePending = false;
    if (Date.now() >= controlErrorUntil) {
      connStatus.textContent = t('paused');
      connStatus.className = 'badge badge-warn';
    }
    paused = true;
  } else {
    var retainedView = IS_SUPERWATCH_MODE && previousState !== 'stopped' &&
      (paused || freezeRenderedView());
    if (Date.now() >= controlErrorUntil) {
      connStatus.textContent = t('stopped');
      connStatus.className = 'badge badge-warn';
    }
    if (retainedView) paused = true;
  }
  updateTimelineInteractionUI();
}

function setDeviceConnected(connected) {
  if (typeof CONFIG !== 'undefined') CONFIG.deviceConnected = connected;
  updateCollectionUI(collectionState);
  renderBinaryHealth();
}
if (typeof window !== 'undefined') {
  if (!window.__waveformViewers) window.__waveformViewers = Object.create(null);
  Object.defineProperty(window.__waveformViewers, viewerKey, { value: { setDeviceConnected: setDeviceConnected }, writable: true, configurable: true, enumerable: true });
}

function startCollection(context) {
  if (replaySession) { replaySession.control('play'); return Promise.resolve({ replay: true }); }
  if (typeof CONFIG !== 'undefined' && CONFIG.deviceConnected === false) return Promise.reject(new Error('Device is disconnected'));
  if (IS_BINARY_WAVEFORM_MODE && renderPaused && acquisitionState === 'running') {
    renderPaused = false;
    updateCollectionUI('running');
    return Promise.resolve({ state: acquisitionState, localResume: true });
  }
  renderPaused = false;
  var opts = {method:'POST'};
  if (IS_VOFA_MODE && vofaChannels.length > 0) {
    opts.headers = {'Content-Type': 'application/json'};
    opts.body = JSON.stringify({
      interval: currentInterval > 0 ? currentInterval : 0.1
    });
  }
  // The backend applies this only inside its shared start transaction.
  var fastest = IS_SUPERWATCH_MODE && context && context.fastest === true;
  if (fastest) {
    opts.headers = {'Content-Type': 'application/json'};
    opts.body = JSON.stringify(withWatchProfile({fastest: true}));
  } else if (IS_SUPERWATCH_MODE && restoredInterval !== null) {
    opts.headers = {'Content-Type': 'application/json'};
    opts.body = JSON.stringify(withWatchProfile({interval: restoredInterval}));
  }
  return (context && context.fetch || fetch)(API_CTRL + 'start', opts)
    .then(function(r){
      return r.json().catch(function(){ return {}; }).then(function(d){
        if (!r.ok) throw new Error(apiErrorMessage(d, r.status));
        return d;
      });
    })
    .then(function(d){
      if (fastest) fastestActive = true;
      if (!fastest && IS_SUPERWATCH_MODE && restoredInterval !== null) {
        restoredInterval = null;
        intervalDirty = false;
        if (Number(d.interval) > 0) syncIntervalFromServer(d.interval);
        scheduleViewerPreferences();
      }
      if (IS_VOFA_MODE && Array.isArray(d.channels)) {
        vofaChannels = normalizeVofaChannels(d.channels);
        notifyVofaChannels();
      }
      acquisitionState = 'running';
      acquisitionError = '';
      controlErrorUntil = 0;
      updateCollectionUI('running');
      renderBinaryHealth();
      notifyVofaStreamState('running');
      // Reconnect SSE if needed
      if (!IS_BINARY_WAVEFORM_MODE && (!es || es.readyState === EventSource.CLOSED)) {
        if (es) es.close();
        es = new EventSource(API_STREAM);
        es.onmessage = sseOnMessage;
        es.onerror = sseOnError;
        es.onopen = sseOnOpen;
      }
      return d;
    })
    .catch(function(err){
      updateCollectionUI('stopped');
      showControlError(err && err.message ? err.message : t('error'));
      throw err;
    });
}
document.getElementById('btn-start').addEventListener('click', function() { startCollection().catch(function() {}); });
if (IS_SUPERWATCH_MODE) document.getElementById('btn-fastest')?.addEventListener('click', function() {
  startCollection({fastest: true}).catch(function() {});
});
document.getElementById('btn-pause').addEventListener('click', function() {
  if (replaySession) { replaySession.control('toggle'); return; }
  if (collectionState === 'stopped') return;
  if (CONFIG.workbenchCapture) return CONFIG.workbenchCapture.pause(collectionState !== 'paused');
  renderPaused = collectionState !== 'paused';
  updateCollectionUI(renderPaused ? 'paused' : 'running');
});
async function stopCollection(context, manual) {
  if (replaySession) { replaySession.control('stop'); return; }
  var send = context && context.fetch || fetch;
  var headers = manual && IS_SUPERWATCH_MODE && CONFIG.superwatchOperatorHeaders
    ? CONFIG.superwatchOperatorHeaders() : {};
  async function stopRequest() {
    var options = {method: 'POST'};
    if (Object.keys(headers).length) options.headers = headers;
    var response = await send(API_CTRL + 'stop', options);
    var result = await response.json().catch(function() { return {}; });
    return { response: response, result: result };
  }
  try {
    var reply = await stopRequest();
    var detail = reply.result.detail;
    if (manual && IS_SUPERWATCH_MODE && reply.response.status === 409 &&
        detail && detail.reason === 'confirm_shared_superwatch_stop' && CONFIG.confirmSharedStop) {
      if (!await CONFIG.confirmSharedStop()) return {cancelled: true};
      headers['X-MKLink-Stop-Ticket'] = detail.ticket;
      reply = await stopRequest();
    }
    if (!reply.response.ok) throw new Error(apiErrorMessage(reply.result, reply.response.status));
    renderPaused = false;
    acquisitionState = 'stopped';
    if (CONFIG.workbenchCapture) CONFIG.workbenchCapture.stopped(viewerKey);
    updateCollectionUI('stopped');
    notifyVofaStreamState('stopped');
    return reply.result;
  } catch (err) {
    showControlError(err && err.message ? err.message : t('error'));
    throw err;
  }
}
var manualStopPending = false;
document.getElementById('btn-stop').addEventListener('click', async function() {
  if (manualStopPending) return;
  manualStopPending = true;
  try { await stopCollection(null, true); }
  catch (_) { /* stopCollection displays the error. */ }
  finally { manualStopPending = false; }
});
var bufferInput = document.getElementById('buffer-input');
bufferInput.addEventListener('input', updateBufferMemoryEstimate);
updateBufferMemoryEstimate();
document.getElementById('btn-apply-buffer').addEventListener('click', function() {
  var val = bufferInput.valueAsNumber;
  if (!Number.isInteger(val) || val < MIN_POINTS || val > MAX_BUFFER_POINTS) {
    showControlError(CONFIG.lang === 'en'
      ? 'Enter a whole number between ' + MIN_POINTS + ' and ' + MAX_BUFFER_POINTS + ' points per channel.'
      : '每个通道的缓存点数必须是 ' + MIN_POINTS + ' 到 ' + MAX_BUFFER_POINTS + ' 之间的整数。');
    return;
  }
  setBufferCapacity(val);
});
function applyCollectionInterval(val, context) {
  if (replaySession) return Promise.reject(new Error('Return to live before changing acquisition interval'));
  var minimumInterval = IS_SUPERWATCH_MODE ? SUPERWATCH_MIN_INTERVAL : 0;
  if (!Number.isFinite(val) || val < minimumInterval || val > 60) {
    setIntervalError(true);
    intervalInput.focus();
    return Promise.reject(new Error('Invalid collection interval'));
  }
  setIntervalError(false);
  intervalDirty = false;
  intervalUpdatePending = true;
  if (CONFIG.workbenchCapture) CONFIG.workbenchCapture.intervalDraft = null;
  return (context && context.fetch || fetch)(API_CTRL + 'interval', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify(withWatchProfile({interval: val}))
  })
    .then(function(r){
      return r.json().catch(function(){ return {}; }).then(function(d){
        if (!r.ok) throw new Error(apiErrorMessage(d, r.status));
        var normalized = Number(d.interval);
        if (!Number.isFinite(normalized) || normalized <= 0 || normalized > 60) {
          throw new Error('Invalid interval response');
        }
        return normalized;
      });
    })
    .then(function(normalized){
      intervalUpdatePending = false;
      restoredInterval = null;
      syncIntervalFromServer(normalized);
      scheduleViewerPreferences();
      return { interval: normalized };
    })
    .catch(function(err){
      intervalUpdatePending = false;
      intervalDirty = false;
      intervalInput.value = String(currentInterval);
      showControlError(err && err.message ? err.message : t('error'));
      throw err;
    });
}
document.getElementById('btn-apply-interval').addEventListener('click', function() {
  applyCollectionInterval(parseFloat(intervalInput.value)).catch(function() {});
});

// Workbench plots receive their initial state from the same poll as their siblings.
if (!CONFIG.workbenchCapture) fetch(API_CTRL + 'status')
  .then(function(r){return r.json()})
  .then(function(d){
    syncDashboardStatus(d);
  })
  .catch(function(){});

// ============================================================
// Bottom panel management
// ============================================================
var rawLogPanel = document.getElementById('raw-log-panel');
var rawLogEl = document.getElementById('raw-log');
var rawLogCountEl = document.getElementById('raw-log-count');
var rawLogOpen = false;
var RAW_LOG_CAPACITY = 5000;
var rawLogLines = new Array(RAW_LOG_CAPACITY);
var rawLogHead = 0;
var rawLogStoredCount = 0;
var rawLogLastPaint = 0;

function rawLogSnapshot() {
  var snapshot = new Array(rawLogStoredCount);
  for (var i = 0; i < rawLogStoredCount; i++) {
    snapshot[i] = rawLogLines[(rawLogHead + i) % RAW_LOG_CAPACITY];
  }
  return snapshot;
}

function paintRawLog(force) {
  if (!rawLogOpen) return;
  var now = performance.now();
  if (!force && now - rawLogLastPaint < 100) return;
  rawLogLastPaint = now;
  var snapshot = rawLogSnapshot();
  rawLogEl.textContent = snapshot.join('\n') + (snapshot.length ? '\n' : '');
  rawLogCountEl.textContent = rawLogLineCount + ' lines';
  rawLogEl.scrollTop = rawLogEl.scrollHeight;
}

function appendRawLogLine(line) {
  if (!rawLogPanel) return;
  if (rawLogStoredCount < RAW_LOG_CAPACITY) {
    rawLogLines[(rawLogHead + rawLogStoredCount) % RAW_LOG_CAPACITY] = line;
    rawLogStoredCount++;
  } else {
    rawLogLines[rawLogHead] = line;
    rawLogHead = (rawLogHead + 1) % RAW_LOG_CAPACITY;
  }
  rawLogLineCount++;
  paintRawLog(false);
}

function formatRawLogTimestamp(milliseconds) {
  var date = new Date(milliseconds);
  if (!Number.isFinite(date.getTime())) return '0000-00-00 00:00:00.000';
  function pad(value, width) { return String(value).padStart(width, '0'); }
  return pad(date.getFullYear(), 4) + '-' + pad(date.getMonth() + 1, 2) + '-' +
    pad(date.getDate(), 2) + ' ' + pad(date.getHours(), 2) + ':' +
    pad(date.getMinutes(), 2) + ':' + pad(date.getSeconds(), 2) + '.' +
    pad(date.getMilliseconds(), 3);
}

function formatRawLogValue(value) {
  if (!Number.isFinite(value)) return 'NaN';
  return String(Number(value.toPrecision(9)));
}

function appendBinaryRawSamples(times, values, itemCount, channelCount) {
  if (!IS_SUPERWATCH_MODE || !rawLogOpen) return;
  for (var sample = 0; sample < itemCount; sample++) {
    var fields = new Array(channelCount);
    for (var channel = 0; channel < channelCount; channel++) {
      fields[channel] = binaryChannelNames[channel] + '=' +
        formatRawLogValue(values[sample * channelCount + channel]);
    }
    appendRawLogLine('[' + formatRawLogTimestamp(times[sample]) + '] ' + fields.join(', '));
  }
}

function clearRawLog() {
  if (!rawLogEl) return;
  rawLogEl.textContent = '';
  rawLogLines = new Array(RAW_LOG_CAPACITY);
  rawLogHead = 0;
  rawLogStoredCount = 0;
  rawLogLineCount = 0;
  rawLogCountEl.textContent = '0 lines';
}

function saveTextContent(filename, content, mimeType) {
  var nativeSave = window.__MKLINK_SAVE_FILE__;
  if (typeof nativeSave === 'function') {
    var nativeResult;
    try {
      nativeResult = nativeSave(filename, content);
    } catch (error) {
      showControlError('Save failed: ' + (error && error.message ? error.message : String(error)));
      return false;
    }
    if (nativeResult && typeof nativeResult.catch === 'function') {
      return nativeResult.catch(function(error) {
        showControlError('Save failed: ' + (error && error.message ? error.message : String(error)));
        return false;
      });
    }
    return nativeResult !== false;
  }
  var blob = new Blob([content], { type: mimeType });
  var url = URL.createObjectURL(blob);
  var link = document.createElement('a');
  link.href = url;
  link.download = filename;
  document.body.appendChild(link);
  link.click();
  document.body.removeChild(link);
  URL.revokeObjectURL(url);
  return true;
}

function saveRawLog() {
  var snapshot = rawLogSnapshot();
  if (!snapshot.length) return false;
  var content = snapshot.join('\n') + '\n';
  var now = new Date();
  function pad(value, width) { return String(value).padStart(width, '0'); }
  var suffix = pad(now.getFullYear(), 4) + pad(now.getMonth() + 1, 2) +
    pad(now.getDate(), 2) + '-' + pad(now.getHours(), 2) +
    pad(now.getMinutes(), 2) + pad(now.getSeconds(), 2);
  var filename = 'superwatch-raw-' + suffix + '.txt';
  return saveTextContent(filename, content, 'text/plain;charset=utf-8;');
}

function setRawLogOpen(open) {
  if (!rawLogPanel) return;
  rawLogOpen = open;
  rawLogPanel.dataset.open = open ? 'true' : 'false';
  if (open) {
    paintRawLog(true);
    resize(); resizeMinimap(); drawChart();
  }
}

function toggleRawLog() { setRawLogOpen(!rawLogOpen); }
rawLogPanel?.querySelector('.panel-header')?.addEventListener('click', function(e) {
  if (e.target.closest('button')) return;
  toggleRawLog();
});
document.getElementById('raw-log-close')?.addEventListener('click', function() { setRawLogOpen(false); });
document.getElementById('raw-log-save')?.addEventListener('click', saveRawLog);
document.getElementById('raw-log-clear')?.addEventListener('click', clearRawLog);

// -- drag resize for raw log --
var panelResizer = document.querySelector('#raw-log-panel .panel-resizer');
var resizingRawLog = false;

panelResizer?.addEventListener('pointerdown', function(e) {
  resizingRawLog = true;
  panelResizer.setPointerCapture(e.pointerId);
  document.body.style.cursor = 'ns-resize';
  document.body.style.userSelect = 'none';
});

panelResizer?.addEventListener('pointermove', function(e) {
  if (!resizingRawLog) return;
  var mainRect = debugMain.getBoundingClientRect();
  var h = Math.round(mainRect.bottom - e.clientY);
  h = Math.max(96, Math.min(h, Math.round(mainRect.height * 0.55)));
  rawLogPanel.style.setProperty('--raw-log-h', h + 'px');
  resize(); drawChart();
});

panelResizer?.addEventListener('pointerup', function(e) {
  resizingRawLog = false;
  panelResizer.releasePointerCapture(e.pointerId);
  document.body.style.cursor = '';
  document.body.style.userSelect = '';
});

// ============================================================
// Watch panel management (Task 6I)
// ============================================================
(function initWatchPanel() {
  var watchResizer = document.getElementById('watch-resizer');
  var watchCollapseBtn = document.getElementById('watch-collapse');
  var resizingWatch = false;

  watchCollapseBtn.addEventListener('click', function() {
    watchCollapsed = !watchCollapsed;
    watchPanel.classList.toggle('collapsed', watchCollapsed);
    watchCollapseBtn.textContent = watchCollapsed ? '▶' : '✕';
    resize(); drawChart();
  });

  watchResizer.addEventListener('pointerdown', function(e) {
    resizingWatch = true;
    watchResizer.classList.add('active');
    watchResizer.setPointerCapture(e.pointerId);
    document.body.style.cursor = 'col-resize';
    document.body.style.userSelect = 'none';
    e.preventDefault();
  });

  watchResizer.addEventListener('pointermove', function(e) {
    if (!resizingWatch) return;
    var wrapRect = document.getElementById('chart-watch-wrap').getBoundingClientRect();
    var chartWrap = document.getElementById('chart-wrap');
    var watchWidth = wrapRect.right - e.clientX;
    watchWidth = Math.max(180, Math.min(watchWidth, wrapRect.width * 0.5));
    watchPanel.style.flex = '0 0 ' + watchWidth + 'px';
    resize(); drawChart();
  });

  watchResizer.addEventListener('pointerup', function(e) {
    resizingWatch = false;
    watchResizer.classList.remove('active');
    watchResizer.releasePointerCapture(e.pointerId);
    document.body.style.cursor = '';
    document.body.style.userSelect = '';
  });
})();

// Update watch table with color-coded values
function isIntegerType(typeName) {
  return /^(rt_)?(u?int(8|16|32|64)(_t)?|u?char|short|ushort|int|uint)$/i.test(typeName || '');
}

function isBoolType(typeName) {
  return /^(bool|boolean)$/i.test(typeName || '');
}

function hasEnumValues(meta) {
  return !!(meta && meta.enumValues && Object.keys(meta.enumValues).length);
}

function normalizeValueFormat(format) {
  if (format === 'decimal') return 'dec';
  if (format === 'binary') return 'bin';
  if (format === 'hexadecimal') return 'hex';
  if (format === 'dec' || format === 'hex' || format === 'bin') return format;
  return 'auto';
}

function bitWidthForMeta(meta) {
  var size = parseInt(meta && meta.size, 10);
  if (Number.isFinite(size) && size > 0) return Math.min(64, size * 8);
  return 32;
}

function integerDisplayValue(value, meta) {
  var n = Math.trunc(Number(value));
  var width = bitWidthForMeta(meta);
  if (/^int/i.test(meta.type || '') && n < 0) {
    var mod = Math.pow(2, width);
    return (mod + n) % mod;
  }
  return n;
}

function formatIntegerHex(value, meta) {
  var n = integerDisplayValue(value, meta);
  var digits = Math.max(2, Math.ceil(bitWidthForMeta(meta) / 4));
  var text = n.toString(16).toUpperCase();
  while (text.length < digits) text = '0' + text;
  return '0x' + text;
}

function formatIntegerBin(value, meta) {
  var n = integerDisplayValue(value, meta);
  var digits = bitWidthForMeta(meta);
  var text = n.toString(2);
  while (text.length < digits) text = '0' + text;
  return '0b' + text;
}

function supportsIntegerFormats(meta) {
  return hasEnumValues(meta) || isIntegerType(meta.type) || isBoolType(meta.type);
}

function formatTypedValue(value, meta, formatOverride) {
  if (!Number.isFinite(value)) return '-';
  var typeName = meta.type || 'number';
  var fmt = normalizeValueFormat(formatOverride || meta.format || 'auto');
  if (hasEnumValues(meta)) {
    var enumKey = String(Math.trunc(value));
    if (fmt === 'auto' && meta.enumValues[enumKey] !== undefined) return meta.enumValues[enumKey];
  }
  if (supportsIntegerFormats(meta)) {
    if (fmt === 'hex') return formatIntegerHex(value, meta);
    if (fmt === 'bin') return formatIntegerBin(value, meta);
    if (isBoolType(typeName) && fmt === 'auto') return value ? 'true' : 'false';
    return String(Math.trunc(value));
  }
  if (isBoolType(typeName)) return value ? 'true' : 'false';
  return value.toFixed(meta.precision || 2);
}

function formatOptionsForMeta(meta) {
  if (supportsIntegerFormats(meta)) return ['auto', 'dec', 'hex', 'bin'];
  return ['auto', 'dec'];
}

function escapeHtml(value) {
  return String(value).replace(/[&<>"']/g, function(ch) {
    return ({'&':'&amp;','<':'&lt;','>':'&gt;','"':'&quot;',"'":'&#39;'})[ch];
  });
}

function renderValueFormatSelect(name, meta) {
  var options = formatOptionsForMeta(meta);
  var current = normalizeValueFormat(meta.format || 'auto');
  if (options.indexOf(current) < 0) current = 'auto';
  var labels = {auto: 'Auto', dec: 'Dec', hex: 'Hex', bin: 'Bin'};
  var html = '<select class="value-format-select" data-name="' + escapeHtml(name) + '" title="Value format">';
  for (var i = 0; i < options.length; i++) {
    var opt = options[i];
    html += '<option value="' + opt + '" label="' + labels[opt] + '"' + (opt === current ? ' selected' : '') + '></option>';
  }
  html += '</select>';
  return html;
}

function parseSmartValue(str, typeName) {
  str = str.trim();
  var isFloat = (typeName === 'float' || typeName === 'double');
  if (/^0[xX]/.test(str)) return { value: parseInt(str, 16), float: false };
  if (/^0[bB]/.test(str)) return { value: parseInt(str.slice(2), 2), float: false };
  if (isFloat || /^\-?\d+\.\d+$/.test(str)) {
    var f = parseFloat(str);
    return { value: f, float: true, double: typeName === 'double' };
  }
  return { value: parseInt(str, 10), float: false };
}

function floatToHexBytes(value, isDouble) {
  var buf = new ArrayBuffer(isDouble ? 8 : 4);
  var dv = new DataView(buf);
  if (isDouble) dv.setFloat64(0, value, false);
  else dv.setFloat32(0, value, false);
  var hex = '';
  for (var i = 0; i < buf.byteLength; i++) hex += dv.getUint8(i).toString(16).toUpperCase().padStart(2, '0');
  return { hex: hex, width: buf.byteLength };
}

function _writeWatchValue(name, valueStr, meta, td) {
  if (replaySession) return;
  var parsed = parseSmartValue(valueStr, meta.type);
  var addr = parseInt(meta.address, 16);
  var width = meta.size;
  var hexValue;
  if (parsed.float) {
    var fb = floatToHexBytes(parsed.value, parsed.double);
    hexValue = fb.hex;
    width = fb.width;
  } else {
    hexValue = parsed.value.toString(16).toUpperCase();
  }
  fetch('/api/memory/write', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({
      addr: '0x' + addr.toString(16).toUpperCase().padStart(8, '0'),
      value: hexValue,
      width: width
    })
  })
  .then(function(r) {
    return r.json().then(function(data) {
      if (!r.ok || data.error) throw new Error(apiErrorMessage(data, r.status));
    });
  })
  .then(function() {
    td.classList.add('watch-val-written');
    var textEl = td.querySelector('.watch-value-text');
    if (textEl) textEl.textContent = valueStr;
    _watchWrittenValues[name] = { displayText: valueStr, time: Date.now() };
    setTimeout(function() {
      td.classList.remove('watch-val-written');
      delete _watchWrittenValues[name];
    }, 3000);
  }).catch(function(error) {
    if (viewerAbortController.signal.aborted) return;
    var reason = CONFIG.displayError ? CONFIG.displayError(error) : String(error);
    showControlError((CONFIG.lang === 'en'
      ? 'Write not confirmed. Check the value before another write. '
      : '未能确认写入成功。请先核对变量值，不要重复写入。') + reason);
  });
}

function getWatchColumnDef(key) {
  for (var i = 0; i < WATCH_COLUMNS.length; i++) {
    if (WATCH_COLUMNS[i].key === key) return WATCH_COLUMNS[i];
  }
  return null;
}

function isWatchColumnVisible(key) {
  var st = watchColumnState[key];
  if (st && st.userVisible !== undefined) return !!st.userVisible;
  if (window.innerWidth <= 640 && (key === 'type' || key === 'y')) return false;
  return !st || st.visible !== false;
}

function getWatchColumnWidth(key) {
  var def = getWatchColumnDef(key);
  var st = watchColumnState[key] || {};
  var minW = def ? def.minWidth : 40;
  var width = Number(st.width || (def ? def.width : minW));
  return Math.max(minW, width);
}

function watchColClass(key) {
  return isWatchColumnVisible(key) ? '' : ' watch-col-hidden';
}

function watchColStyle(key) {
  return 'width:' + getWatchColumnWidth(key) + 'px;min-width:' + getWatchColumnWidth(key) + 'px;';
}

function renderWatchHeader() {
  var row = document.getElementById('watch-table-head-row');
  if (!row) return;
  stopWatchColumnResize();
  var html = '';
  // Delete button column at the front
  html += '<th class="watch-col-delete"></th>';
  for (var i = 0; i < WATCH_COLUMNS.length; i++) {
    var col = WATCH_COLUMNS[i];
    html += '<th data-col="' + col.key + '" class="' + watchColClass(col.key) + '" style="' + watchColStyle(col.key) + '">' +
      '<span class="watch-th-content"><span class="watch-th-label">' + escapeHtml(col.label) + '</span></span>' +
      '<span class="watch-col-resizer" data-col="' + col.key + '"></span>' +
      '</th>';
  }
  row.innerHTML = html;
  bindWatchColumnResizers();
}

function renderWatchColumnsMenu() {
  var menu = document.getElementById('watch-columns-menu');
  if (!menu) return;
  var html = '';
  for (var i = 0; i < WATCH_COLUMNS.length; i++) {
    var col = WATCH_COLUMNS[i];
    html += '<label><input type="checkbox" class="watch-column-toggle" data-col="' + col.key + '"' + (isWatchColumnVisible(col.key) ? ' checked' : '') + '> ' + escapeHtml(col.label) + '</label>';
  }
  menu.innerHTML = html;
  var toggles = menu.querySelectorAll('.watch-column-toggle');
  for (var ti = 0; ti < toggles.length; ti++) {
    toggles[ti].addEventListener('change', function() {
      setWatchColumnVisible(this.dataset.col, this.checked);
    });
  }
}

function setWatchColumnVisible(key, visible) {
  if (!watchColumnState[key]) watchColumnState[key] = {};
  watchColumnState[key].visible = !!visible;
  watchColumnState[key].userVisible = !!visible;
  _watchStructGen++;
  updateWatchTable();
}

function setWatchColumnWidth(key, width) {
  var def = getWatchColumnDef(key);
  if (!def) return;
  if (!watchColumnState[key]) watchColumnState[key] = {};
  watchColumnState[key].width = Math.max(def.minWidth, Math.round(Number(width) || def.width));
}

function _applyColumnWidthLive(key) {
  var w = getWatchColumnWidth(key);
  var th = document.querySelector('#watch-table thead th[data-col="' + key + '"]');
  if (th) { th.style.width = w + 'px'; th.style.minWidth = w + 'px'; }
  var tds = document.querySelectorAll('#watch-table tbody td[data-col="' + key + '"]');
  for (var i = 0; i < tds.length; i++) {
    tds[i].style.width = w + 'px';
    tds[i].style.minWidth = w + 'px';
  }
}

function stopWatchColumnResize() {
  if (watchColumnResize) {
    var th = document.querySelector(
      '#watch-table thead th[data-col="' + watchColumnResize.key + '"]'
    );
    if (th) th.classList.remove('resizing');
  }
  if (watchColumnResize && watchColumnResizeRafId) _applyColumnWidthLive(watchColumnResize.key);
  watchColumnResize = null;
  if (watchColumnResizeRafId) {
    cancelAnimationFrame(watchColumnResizeRafId);
    watchColumnResizeRafId = 0;
  }
  document.body.style.cursor = '';
  document.body.style.userSelect = '';
  if (watchColumnResizeAbortController) {
    var controller = watchColumnResizeAbortController;
    watchColumnResizeAbortController = null;
    controller.abort();
  }
}

function bindWatchColumnResizers() {
  var resizers = document.querySelectorAll('.watch-col-resizer');

  function _onMove(e) {
    if (!watchColumnResize) return;
    var newW = watchColumnResize.startWidth + e.clientX - watchColumnResize.startX;
    setWatchColumnWidth(watchColumnResize.key, newW);
    cancelAnimationFrame(watchColumnResizeRafId);
    watchColumnResizeRafId = requestAnimationFrame(function() {
      watchColumnResizeRafId = 0;
      if (watchColumnResize) _applyColumnWidthLive(watchColumnResize.key);
    });
  }
  function _onUp() {
    stopWatchColumnResize();
  }
  for (var i = 0; i < resizers.length; i++) {
    resizers[i].addEventListener('mousedown', function(e) {
      e.preventDefault();
      stopWatchColumnResize();
      var key = this.dataset.col;
      watchColumnResize = {
        key: key,
        startX: e.clientX,
        startWidth: getWatchColumnWidth(key)
      };
      var th = this.closest('th');
      if (th) th.classList.add('resizing');
      document.body.style.cursor = 'col-resize';
      document.body.style.userSelect = 'none';
      watchColumnResizeAbortController = new AbortController();
      document.addEventListener('mousemove', _onMove, {
        signal: watchColumnResizeAbortController.signal
      });
      document.addEventListener('mouseup', _onUp, {
        signal: watchColumnResizeAbortController.signal
      });
    });
  }
}

var _watchStructGen = 0;  // bumped on structural changes (add/remove channel)
var _watchWrittenValues = {};  // name -> {displayText, time} for write highlight
var _watchLastRenderGen = -1;
var _watchNarrow = window.innerWidth <= 640;

// Look up a specific tree node by dotted path (e.g. "heaterState.fanConfig")
function _findTreeNode(path) {
  if (!path) return null;
  var parts = path.split('.');
  var baseName = parts[0];
  var tree = _inspectCache[baseName];
  if (!tree) return null;
  // If path is just the root name, return the tree itself
  if (parts.length === 1) return tree;
  // Walk the children for each subsequent part
  var node = tree;
  for (var i = 1; i < parts.length; i++) {
    if (!node.children) return null;
    var found = false;
    for (var j = 0; j < node.children.length; j++) {
      if (node.children[j].name === parts[i]) {
        node = node.children[j];
        found = true;
        break;
      }
    }
    if (!found) return null;
  }
  return node;
}

function _buildWatchRowHtml(name, m) {
  var pts = m.ringBuf;
  var latest = pts ? pts.latest() : null;
  var isStruct = (CHANNEL_METADATA[name] && CHANNEL_METADATA[name].source === 'struct')
    || (!CHANNEL_METADATA[name] && (!latest || (pts && pts.count === 0)) && name.indexOf('.') < 0);
  var cur = latest ? formatTypedValue(latest.y, m) : '-';
  var typeText = m.type || 'number';
  var unitText = m.unit || '-';
  var yState = channelYState[name] || {};
  var yManual = yState.autoRange === false;
  var yMin = (yState.manualMin !== undefined && yState.manualMin !== null) ? yState.manualMin : '';
  var yMax = (yState.manualMax !== undefined && yState.manualMax !== null) ? yState.manualMax : '';
  var valClass = latest ? classifyWatchValue(m, latest.y) : 'watch-val-ok';
  // Precisely check if THIS name is a struct node with expandable children
  var treeNode = _findTreeNode(name);
  var hasChildren;
  if (treeNode) {
    hasChildren = treeNode.children && treeNode.children.length > 0
      && treeNode.kind !== 'bitfield' && !treeNode.enumValues;
  } else {
    // No cached tree: show expand button for struct-sourced items or top-level names
    var baseName = name.split('.')[0];
    var treeCached = !!_inspectCache[baseName];
    if (treeCached) {
      hasChildren = false; // tree exists but this path not found -> leaf
    } else {
      // No tree cached yet: guess based on metadata / name pattern
      hasChildren = (CHANNEL_METADATA[name] && CHANNEL_METADATA[name].source === 'struct')
        || (name.indexOf('.') < 0);
    }
  }
  var isExpanded = !!_expandedRows[name];
  var expandHtml = hasChildren
    ? '<button class="watch-expand-btn' + (isExpanded ? ' expanded' : '') + '" data-name="' + escapeHtml(name) + '" title="Expand struct">' + (isExpanded ? '▼' : '▶') + '</button>'
    : '<span style="display:inline-block;width:14px;flex:0 0 auto;"></span>';
  var visHtml = isStruct
    ? '<span style="display:inline-block;width:14px;flex:0 0 auto;"></span>'
    : '<input type="checkbox" class="watch-visible-toggle" data-name="' + escapeHtml(name) + '"' + (m.visible !== false ? ' checked' : '') + ' title="Show channel">';
  var yHtml = isStruct ? '' : (
    '<span class="watch-y-cell">' +
      '<select class="watch-y-mode" data-name="' + escapeHtml(name) + '" title="Y axis mode">' +
        '<option value="auto"' + (!yManual ? ' selected' : '') + ' label="Auto"></option>' +
        '<option value="manual"' + (yManual ? ' selected' : '') + ' label="Manual"></option>' +
      '</select>' +
      '<input class="watch-y-min" data-name="' + escapeHtml(name) + '" type="number" step="any" placeholder="min" value="' + escapeHtml(yMin) + '"' + (!yManual ? ' disabled' : '') + '>' +
      '<input class="watch-y-max" data-name="' + escapeHtml(name) + '" type="number" step="any" placeholder="max" value="' + escapeHtml(yMax) + '"' + (!yManual ? ' disabled' : '') + '>' +
    '</span>'
  );
  return '<tr data-channel="' + escapeHtml(name) + '">' +
    '<td class="watch-col-delete"><button class="watch-delete-btn" data-name="' + escapeHtml(name) + '" title="Remove">&times;</button></td>' +
    '<td data-col="name" class="' + watchColClass('name') + '" style="' + watchColStyle('name') + 'color:' + m.color + '"><span class="watch-name-cell">' + expandHtml + visHtml + '<span class="watch-name-text">' + escapeHtml(signalLabel(name)) + '</span></span></td>' +
    '<td data-col="type" class="' + watchColClass('type') + '" style="' + watchColStyle('type') + '">' + escapeHtml(typeText) + '</td>' +
    '<td data-col="value" class="' + valClass + watchColClass('value') + (_watchWrittenValues[name] ? ' watch-val-written' : '') + '" style="' + watchColStyle('value') + '"><span class="watch-value-cell"><span class="watch-value-text">' + escapeHtml(_watchWrittenValues[name] ? _watchWrittenValues[name].displayText : cur) + '</span>' + (isStruct ? '' : renderValueFormatSelect(name, m)) + '</span></td>' +
    '<td data-col="y" class="' + watchColClass('y') + '" style="' + watchColStyle('y') + '">' + yHtml + '</td>' +
    '<td data-col="unit" class="' + watchColClass('unit') + '" style="' + watchColStyle('unit') + '">' + escapeHtml(unitText) + '</td>' +
    '</tr>';
}

function _buildChildRowHtml(child, parentPath, depth, parentColor, isLast, ancestorPipe) {
  var childPath = parentPath ? parentPath + '.' + child.name : child.name;
  ancestorPipe = ancestorPipe || []; // true at each depth level if vertical line continues
  var typeStr = child.type || child.kind || '-';
  var valStr = child.value !== undefined ? String(child.value) : '-';
  var isSubStruct = child.children && child.children.length > 0 && child.kind !== 'bitfield' && !child.enumValues;
  var isEnum = child.enumValues && child.enumValues.length > 0;
  var isBitfield = child.kind === 'bitfield';
  var isExpanded = !!_expandedRows[childPath];
  // Check if this child is already in FIELDS (plottable)
  var isPlotted = !!FIELDS[childPath];

  // For enum fields, resolve the enum name
  var displayVal = valStr;
  if (isEnum && child.value !== undefined) {
    var numVal = parseInt(child.value);
    for (var ei = 0; ei < child.enumValues.length; ei++) {
      if (child.enumValues[ei].value === numVal) {
        displayVal = child.enumValues[ei].name;
        break;
      }
    }
  }
  // For bitfields, show 0/1 as boolean style
  if (isBitfield && child.value !== undefined) {
    displayVal = child.value === '1' || child.value === 1 ? 'true' : 'false';
  }

  var html = '<tr class="watch-child-row" data-child-path="' + escapeHtml(childPath) + '">';
  // Empty delete column for alignment with parent
  html += '<td class="watch-col-delete"></td>';
  // Name cell with tree guide lines
  html += '<td data-col="name" style="color:' + (parentColor || 'var(--muted)') + '"><span class="watch-name-cell">';
  // Tree guide: ancestor vertical pipes
  html += '<span class="watch-tree-guide">';
  for (var di = 0; di < ancestorPipe.length; di++) {
    html += '<span class="tree-vpipe' + (ancestorPipe[di] ? '' : ' off') + '"></span>';
  }
  // Branch node: lines are pseudo-elements, widget is the only real child
  html += '<span class="tree-node' + (isLast ? '' : ' full') + '">';
  if (isSubStruct) {
    html += '<button class="watch-expand-btn' + (isExpanded ? ' expanded' : '') + '" data-name="' + escapeHtml(childPath) + '" title="Expand sub-struct">' + (isExpanded ? '▼' : '▶') + '</button>';
  } else {
    // Both regular leaf members AND bitfields get the add-to-chart checkbox
    html += '<input type="checkbox" class="watch-child-add-toggle" data-child-path="' + escapeHtml(childPath) + '"' + (isPlotted ? ' checked' : '') + ' title="Add to chart">';
  }
  html += '</span>';
  html += '</span>';
  html += '<span class="watch-name-text">' + escapeHtml(child.name || '-') + '</span></span></td>';
  // Type cell
  html += '<td data-col="type" style="font-size:10px;color:var(--muted)">' + escapeHtml(typeStr);
  if (isBitfield) html += ' [' + (child.bit_offset || 0) + ':' + (child.bit_size || '?') + ']';
  html += '</td>';
  // Value cell
  html += '<td data-col="value">';
  html += '<span class="watch-child-value" style="color:var(--fg)"' +
    (isEnum ? ' data-enum=\'' + escapeHtml(JSON.stringify(child.enumValues)) + '\'' : '') +
    (isBitfield ? ' data-bitfield="1"' : '') +
    '>' + escapeHtml(displayVal) + '</span>';
  // Enum info icon with tooltip
  if (isEnum) {
    var tipLines = [];
    for (var ti = 0; ti < child.enumValues.length; ti++) {
      var ev = child.enumValues[ti];
      tipLines.push(ev.name + ' = ' + ev.value);
    }
    html += ' <span class="enum-info-icon" data-tooltip="' + escapeHtml(tipLines.join('\n')) + '">&#9432;</span>';
  }
  html += '</td>';
  html += '<td data-col="y"></td>';
  html += '<td data-col="unit"></td>';
  html += '</tr>';
  // Recurse for expanded sub-structs or always-rendered bitfields
  if (child.children) {
    // Build ancestor pipe mask for children:
    // current ancestors + whether this node's vertical line continues
    var childAncestor = ancestorPipe.slice();
    if (isSubStruct || (!isSubStruct && !isBitfield)) {
      // For sub-structs and bitfield containers, vertical line continues if not last
      // For bitfield groups, parent line always continues
    }
    childAncestor.push(!isLast);
    if (isSubStruct) {
      if (isExpanded) {
        for (var i = 0; i < child.children.length; i++) {
          html += _buildChildRowHtml(child.children[i], childPath, depth + 1, parentColor, i === child.children.length - 1, childAncestor);
        }
      }
    } else {
      for (var j = 0; j < child.children.length; j++) {
        html += _buildChildRowHtml(child.children[j], childPath, depth + 1, parentColor, j === child.children.length - 1, childAncestor);
      }
    }
  }
  return html;
}

function _rebuildWatchTable() {
  var tbody = document.getElementById('watch-tbody');
  // Skip rebuild if any row is being edited (dblclick editing in progress)
  if (tbody.querySelector('tr.watch-editing')) return;
  renderWatchHeader();
  var names = sortedFieldNames();
  var html = '';
  for (var i = 0; i < names.length; i++) {
    var name = names[i];
    // Skip child members if their parent struct is also in FIELDS
    // (they will be shown in the parent's expanded tree instead)
    if (name.indexOf('.') >= 0) {
      var baseName = name.split('.')[0];
      if (FIELDS[baseName]) {
        continue;
      }
    }
    html += _buildWatchRowHtml(name, FIELDS[name]);
    // Insert expanded child rows if this row is expanded
    if (_expandedRows[name]) {
      var baseName = name.split('.')[0];
      var tree = _inspectCache[baseName];
      if (tree && tree.children) {
        var color = FIELDS[name] ? FIELDS[name].color : 'var(--muted)';
        for (var c = 0; c < tree.children.length; c++) {
          html += _buildChildRowHtml(tree.children[c], baseName, 0, color, c === tree.children.length - 1, []);
        }
      }
    }
  }
  tbody.innerHTML = html;
  _watchLastRenderGen = _watchStructGen;
  _bindWatchDelegates(tbody);
  renderWatchColumnsMenu();
}

function _bindWatchDelegates(tbody) {
  if (tbody._delegatesBound) return;
  tbody._delegatesBound = true;
  tbody.addEventListener('change', function(e) {
    var el = e.target;
    if (el.classList.contains('watch-visible-toggle')) {
      setChannelVisible(el.dataset.name, el.checked);
    } else if (el.classList.contains('watch-child-add-toggle')) {
      var childPath = el.dataset.childPath;
      if (el.checked) {
        superwatchAddName(childPath);
      } else {
        removeWatchChannel(childPath);
        if (!replaySession && typeof IS_SUPERWATCH_MODE !== 'undefined' && IS_SUPERWATCH_MODE) {
          fetch(API_SW + 'remove', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({name:childPath})});
        }
      }
    } else if (el.classList.contains('value-format-select')) {
      var ch = FIELDS[el.dataset.name];
      if (ch) {
        ch.format = normalizeValueFormat(el.value);
        var latest = ch.ringBuf ? ch.ringBuf.latest() : null;
        var textEl = el.closest('.watch-value-cell').querySelector('.watch-value-text');
        if (textEl) textEl.textContent = latest ? formatTypedValue(latest.y, ch) : '-';
      }
    } else if (el.classList.contains('watch-y-mode')) {
      setChannelYMode(el.dataset.name, el.value, el.closest('tr'));
    } else if (el.classList.contains('watch-y-min') || el.classList.contains('watch-y-max')) {
      updateManualYFromRow(el.dataset.name, el.closest('tr'));
    }
  });
  tbody.addEventListener('click', function(e) {
    // Struct expand/collapse button (works for both top-level and sub-structs)
    var expandBtn = e.target.closest('.watch-expand-btn');
    if (expandBtn) {
      if (replaySession) return;
      e.stopPropagation();
      var name = expandBtn.dataset.name;
      if (_expandedRows[name]) {
        delete _expandedRows[name];
        _watchStructGen++;
        _rebuildWatchTable();
      } else {
        var baseName = name.split('.')[0];
        if (_inspectCache[baseName]) {
          _expandedRows[name] = true;
          _watchStructGen++;
          _rebuildWatchTable();
        } else {
          fetch(API_SW + 'inspect?name=' + encodeURIComponent(name))
            .then(function(r){ return r.json(); })
            .then(function(d){
              if (d.tree) {
                _inspectCache[baseName] = d.tree;
                _expandedRows[name] = true;
                _watchStructGen++;
                _rebuildWatchTable();
              }
            })
            .catch(function(){});
        }
      }
      return;
    }
    var btn = e.target.closest('.watch-delete-btn');
    if (!btn) return;
    var n = btn.dataset.name;
    if (!n) return;
    e.stopPropagation();
    removeWatchChannel(n);
    if (!replaySession && typeof IS_SUPERWATCH_MODE !== 'undefined' && IS_SUPERWATCH_MODE) {
      fetch(API_SW + 'remove', {method:'POST', headers:{'Content-Type':'application/json'}, body:JSON.stringify({name:n})});
    }
  });
  // Global enum tooltip (fixed position, not clipped by overflow)
  var enumTip = document.getElementById('enum-tooltip');
  if (enumTip) {
    tbody.addEventListener('mouseover', function(e) {
      var icon = e.target.closest('.enum-info-icon');
      if (!icon) { enumTip.style.display = 'none'; return; }
      var text = icon.getAttribute('data-tooltip');
      if (!text) return;
      enumTip.textContent = text;
      enumTip.style.display = 'block';
      var r = icon.getBoundingClientRect();
      enumTip.style.left = r.left + 'px';
      enumTip.style.top = (r.bottom + 4) + 'px';
    });
    tbody.addEventListener('mouseout', function(e) {
      var icon = e.target.closest('.enum-info-icon');
      if (icon) enumTip.style.display = 'none';
    });
  }
  // Watch value editing: double-click to edit
  tbody.addEventListener('dblclick', function(e) {
    if (replaySession) return;
    var td = e.target.closest('td[data-col="value"]');
    if (!td) return;
    var tr = td.closest('tr[data-channel]');
    if (!tr) return;
    var name = tr.getAttribute('data-channel');
    if (!name || !FIELDS[name] || !CHANNEL_METADATA[name]) return;
    if (td.querySelector('.watch-cell-edit')) return;
    var meta = CHANNEL_METADATA[name];
    var textEl = td.querySelector('.watch-value-text');
    if (!textEl) return;
    var oldText = textEl.textContent;
    tr.classList.add('watch-editing');
    var input = document.createElement('input');
    input.type = 'text';
    input.className = 'watch-cell-edit';
    input.value = oldText;
    textEl.style.display = 'none';
    textEl.parentNode.insertBefore(input, textEl);
    input.focus();
    input.select();
    var committed = false;
    function commit() {
      if (committed) return;
      committed = true;
      var newVal = input.value.trim();
      tr.classList.remove('watch-editing');
      textEl.style.display = '';
      if (input.parentNode) input.parentNode.removeChild(input);
      if (newVal && newVal !== oldText) {
        _writeWatchValue(name, newVal, meta, td);
      }
    }
    function cancel() {
      if (committed) return;
      committed = true;
      tr.classList.remove('watch-editing');
      textEl.style.display = '';
      if (input.parentNode) input.parentNode.removeChild(input);
    }
    input.addEventListener('keydown', function(e) {
      if (e.key === 'Enter') { e.preventDefault(); commit(); }
      if (e.key === 'Escape') { e.preventDefault(); cancel(); }
    });
    input.addEventListener('blur', cancel);
  });
}

function updateWatchTable() {
  var tbody = document.getElementById('watch-tbody');
  // A value update must not replace the header, its listeners or an active drag.
  var narrow = window.innerWidth <= 640;
  if (_watchNarrow !== narrow) {
    _watchNarrow = narrow;
    _watchStructGen++;
  }
  if (_watchStructGen !== _watchLastRenderGen) {
    document.getElementById('watch-count').textContent = sortedFieldNames().length + ' ch';
    _rebuildWatchTable();
    return;
  }

  // Lightweight: only update value cells and classification
  var rows = tbody.querySelectorAll('tr[data-channel]');
  for (var ri = 0; ri < rows.length; ri++) {
    var row = rows[ri];
    if (row.classList.contains('watch-editing')) continue;
    var name = row.getAttribute('data-channel');
    var m = FIELDS[name];
    if (!m) continue;
    var pts = m.ringBuf;
    var latest = pts.latest();
    var cur = latest ? formatTypedValue(latest.y, m) : '-';
    var valClass = latest ? classifyWatchValue(m, latest.y) : 'watch-val-ok';
    var valTd = row.querySelector('td[data-col="value"]');
    if (valTd) {
      // If highlighted (written), check if enough time passed and polled value matches
      if (_watchWrittenValues[name]) {
        var written = _watchWrittenValues[name];
        var elapsed = Date.now() - written.time;
        if (elapsed > 1500 && cur === written.displayText) {
          valTd.classList.remove('watch-val-written');
          delete _watchWrittenValues[name];
        } else {
          continue;
        }
      }
      var textEl = valTd.querySelector('.watch-value-text');
      if (textEl) textEl.textContent = cur;
      // Update classification classes, preserve write highlight
      var baseClass = watchColClass('value');
      var newClass = valClass + baseClass;
      if (valTd.classList.contains('watch-val-written')) newClass += ' watch-val-written';
      valTd.className = newClass;
    }
  }

  // Update child row values from live data
  var childRows = tbody.querySelectorAll('tr.watch-child-row');
  for (var ci = 0; ci < childRows.length; ci++) {
    var cRow = childRows[ci];
    var cPath = cRow.getAttribute('data-child-path');
    var cField = FIELDS[cPath];
    var cValSpan = cRow.querySelector('.watch-child-value');
    if (!cValSpan) continue;
    if (cField && cField.ringBuf) {
      var cLatest = cField.ringBuf.latest();
      if (cLatest) {
        var enumAttr = cValSpan.getAttribute('data-enum');
        var isBf = cValSpan.getAttribute('data-bitfield');
        if (isBf) {
          cValSpan.textContent = (Math.round(cLatest.y) === 1) ? 'true' : 'false';
        } else if (enumAttr) {
          try {
            var evList = JSON.parse(enumAttr);
            var numV = Math.round(cLatest.y);
            var resolved = String(numV);
            for (var ei = 0; ei < evList.length; ei++) {
              if (evList[ei].value === numV) { resolved = evList[ei].name; break; }
            }
            cValSpan.textContent = resolved + ' (' + numV + ')';
          } catch(_) {
            cValSpan.textContent = formatTypedValue(cLatest.y, cField);
          }
        } else {
          cValSpan.textContent = formatTypedValue(cLatest.y, cField);
        }
      }
    }
  }
}

var _removedChannels = {};
var _inspectCache = {};   // name -> tree object from /api/superwatch/inspect
var _expandedRows = {};   // name -> true (tracks which watch rows are expanded)

// Resolve enum name for a dotted path from inspect cache
function _resolveEnumName(path, rawValue) {
  var node = _findTreeNode(path);
  if (!node || !node.enumValues) return null;
  var num = Math.round(rawValue);
  for (var i = 0; i < node.enumValues.length; i++) {
    if (node.enumValues[i].value === num) return node.enumValues[i].name;
  }
  return null;
}

function removeWatchChannel(name) {
  _removedChannels[name] = true;
  delete _expandedRows[name];
  var baseName = name.split('.')[0];
  // Only clear inspect cache if no other channels use the same base struct
  var otherUsers = false;
  for (var k in FIELDS) { if (k !== name && k.split('.')[0] === baseName) { otherUsers = true; break; } }
  if (!otherUsers) delete _inspectCache[baseName];
  if (FIELDS[name]) {
    if (FIELDS[name].ringBuf) FIELDS[name].ringBuf.clear();
    delete FIELDS[name];
    markFieldOrderDirty();
  }
  delete CHANNEL_METADATA[name];
  _watchStructGen++;
  updateWatchTable();
  drawChart();
}

function applyChannelMetadata(channels, purge) {
  if (!channels) return;
  for (var name in channels) {
    if (!channels.hasOwnProperty(name)) continue;
    var meta = channels[name] || {};
    CHANNEL_METADATA[name] = Object.assign({}, CHANNEL_METADATA[name] || {}, meta);
    if (!FIELDS[name]) {
      FIELDS[name] = {
        color: channelDefaultColor(name, COLORS[Object.keys(FIELDS).length % COLORS.length]),
        ringBuf: new RingBuffer(waveformMainRingCapacity()),
        visible: meta.source !== 'struct',
        unit: "",
        type: meta.type || "number",
        size: meta.size || "",
        format: "auto",
        enumValues: null,
        precision: 2,
        thresholds: null
      };
      markFieldOrderDirty();
      _watchStructGen++;
    }
    if (FIELDS[name]) {
      if (meta.type !== undefined) FIELDS[name].type = meta.type;
      if (meta.size !== undefined) FIELDS[name].size = meta.size;
      if (meta.unit !== undefined) FIELDS[name].unit = meta.unit;
      if (meta.enumValues !== undefined) FIELDS[name].enumValues = meta.enumValues;
      if (meta.format !== undefined) FIELDS[name].format = normalizeValueFormat(meta.format);
    }
  }
  // Only purge absent channels on full metadata updates (SSE), not on individual adds
  if (purge !== false) {
    var chSet = {};
    for (var k in channels) { if (channels.hasOwnProperty(k)) chSet[k] = true; }
    var removed = [];
    for (var fn in CHANNEL_METADATA) {
      if (CHANNEL_METADATA.hasOwnProperty(fn) && !chSet[fn] && !(_removedChannels[fn])) {
        removed.push(fn);
      }
    }
    for (var ri = 0; ri < removed.length; ri++) {
      _removedChannels[removed[ri]] = true;
      if (FIELDS[removed[ri]] && FIELDS[removed[ri]].ringBuf) FIELDS[removed[ri]].ringBuf.clear();
      delete FIELDS[removed[ri]];
      markFieldOrderDirty();
      delete CHANNEL_METADATA[removed[ri]];
    }
    if (removed.length > 0) _watchStructGen++;
  }
  if (splitChannelName && !FIELDS[splitChannelName]) clearSplitChannel();
  updateWatchTable();
}

function setChannelVisible(name, visible) {
  var meta = FIELDS[name];
  if (!meta) return;
  meta.visible = !!visible;
  if (signalSubset && visible) signalSubset.add(name);
  if (!meta.visible && splitChannelName === name) clearSplitChannel();
  if (meta.visible) delete hiddenChannelNames[name];
  else hiddenChannelNames[name] = true;
  var chip = document.querySelector('#var-selector .chip[data-name="' + cssEscape(name) + '"]');
  if (chip) chip.classList.toggle('active', meta.visible);
  updateWatchTable();
  updateChartLegend();
  drawChart();
  drawMinimap();
  if (chartLegend) chartLegend.dispatchEvent(new CustomEvent('mklink:visibility', {bubbles:true, detail:{path:name, visible:meta.visible}}));
}

function cssEscape(value) {
  if (window.CSS && window.CSS.escape) return window.CSS.escape(value);
  return String(value).replace(/["\\]/g, '\\$&');
}

function ensureChannelYState(name) {
  if (!channelYState[name]) {
    channelYState[name] = { zoom: 1, offset: 0, autoRange: true, manualMin: null, manualMax: null };
  }
  return channelYState[name];
}

function setChannelYMode(name, mode, rowEl) {
  var ys = ensureChannelYState(name);
  if (mode === 'manual') {
    var row = rowEl || findWatchRow(name);
    var rowMin = row ? parseNullableNumber((row.querySelector('.watch-y-min') || {}).value) : null;
    var rowMax = row ? parseNullableNumber((row.querySelector('.watch-y-max') || {}).value) : null;
    ys.autoRange = false;
    ys.zoom = 1;
    ys.offset = 0;
    var range = getChannelYRange(name);
    if (rowMin !== null) ys.manualMin = rowMin;
    else if (ys.manualMin === null || ys.manualMin === undefined) ys.manualMin = range ? range.yMin : 0;
    if (rowMax !== null) ys.manualMax = rowMax;
    else if (ys.manualMax === null || ys.manualMax === undefined) ys.manualMax = range ? range.yMax : 1;
  } else {
    channelYState[name] = { zoom: 1, offset: 0, autoRange: true, manualMin: null, manualMax: null };
  }
  _watchStructGen++;
  updateWatchTable();
  drawChart();
}

function updateManualYFromRow(name, rowEl) {
  var row = rowEl || findWatchRow(name);
  if (!row) return;
  var minInput = row.querySelector('.watch-y-min');
  var maxInput = row.querySelector('.watch-y-max');
  var minVal = parseNullableNumber(minInput ? minInput.value : null);
  var maxVal = parseNullableNumber(maxInput ? maxInput.value : null);
  var ys = ensureChannelYState(name);
  ys.autoRange = false;
  ys.zoom = 1;
  ys.offset = 0;
  ys.manualMin = minVal;
  ys.manualMax = maxVal;
  drawChart();
}

function findWatchRow(name) {
  var rows = document.querySelectorAll('#watch-tbody tr');
  for (var i = 0; i < rows.length; i++) {
    var nameText = rows[i].querySelector('.watch-name-text');
    if (nameText && nameText.textContent.trim() === name) return rows[i];
  }
  return null;
}

function captureSuperwatchTimelineSpanIfReady() {
  if (!IS_SUPERWATCH_MODE || superwatchDefaultTimelineSpan !== null ||
      !superwatchTimelineCapturePending) return false;
  var dataSpan = 0;
  if (binaryBufferedSamples >= RING_BUFFER_CAPACITY &&
      Number.isFinite(binaryBufferStart) && Number.isFinite(binaryBufferEnd)) {
    dataSpan = binaryBufferEnd - binaryBufferStart;
  } else {
    for (var name in FIELDS) {
      if (!FIELDS.hasOwnProperty(name)) continue;
      var ring = FIELDS[name].ringBuf;
      if (!ring || ring.count < INITIAL_RING_BUFFER_CAPACITY) continue;
      var oldest = ring.oldest();
      var latest = ring.latest();
      if (oldest && latest) dataSpan = Math.max(dataSpan, latest.t - oldest.t);
    }
  }
  if (!(dataSpan > 0)) return false;
  superwatchDefaultTimelineSpan = dataSpan / DEFAULT_TIMELINE_ZOOM;
  superwatchTimelineCapturePending = false;
  // Learning the initial buffer duration must not overwrite a later user zoom.
  // Keep the measured default available for an explicit axis reset.
  if (superwatchTimelineUserAdjusted) return true;
  superwatchTimelineSpan = superwatchDefaultTimelineSpan;
  superwatchTimelineLag = 0;
  timelineView.offset = 1;
  return true;
}

var binaryCapacityRequester = null;
var binaryCapacityPending = false;
var binaryCapacityOperation = null;
function setBinaryCapacityRequester(requester) {
  binaryCapacityRequester = requester;
  if (requester) setBufferCapacity(RING_BUFFER_CAPACITY);
}

function prepareBufferCapacity(newCapacity) {
  var capacity = IS_SUPERWATCH_MODE && !binaryDetailEnabled ? SUPERWATCH_MAIN_RING_CAPACITY : newCapacity;
  var prepared = Object.create(null);
  for (var name in FIELDS) {
    if (FIELDS.hasOwnProperty(name)) prepared[name] = new RingBuffer(capacity);
  }
  return { rings: prepared, committed: false };
}

function setBufferCapacity(newCapacity, confirmed, prepared) {
  newCapacity = Math.floor(Number(newCapacity));
  if (!Number.isFinite(newCapacity)) return false;
  newCapacity = Math.max(MIN_POINTS, Math.min(MAX_BUFFER_POINTS, newCapacity));
  if (binaryCapacityPending && !confirmed) return false;
  try { prepared = prepared || prepareBufferCapacity(newCapacity); }
  catch (error) {
    var rejectedInput = document.getElementById('buffer-input');
    if (rejectedInput) rejectedInput.value = String(RING_BUFFER_CAPACITY);
    updateBufferMemoryEstimate();
    showControlError(error && error.message ? error.message : String(error));
    return false;
  }
  if (binaryCapacityRequester && !confirmed) {
    binaryCapacityPending = true;
    var previousCapacity = RING_BUFFER_CAPACITY;
    var workerConfirmed = false;
    var recoveryFailed = false;
    var button = document.getElementById('btn-apply-buffer');
    if (button) button.disabled = true;
    binaryCapacityOperation = Promise.resolve().then(function() { return binaryCapacityRequester(newCapacity); })
      .then(function() {
        workerConfirmed = true;
        if (!viewerAbortController.signal.aborted) setBufferCapacity(newCapacity, true, prepared);
      })
      .catch(function(error) {
        if (viewerAbortController.signal.aborted) return;
        // Rendering errors after commit must not roll back only the Worker.
        return Promise.resolve().then(function() {
          if (workerConfirmed && !prepared.committed) return binaryCapacityRequester(previousCapacity);
        }).then(function() {
          if (viewerAbortController.signal.aborted) return;
          var input = document.getElementById('buffer-input');
          if (input) input.value = String(RING_BUFFER_CAPACITY);
          updateBufferMemoryEstimate();
          showControlError(error && error.message ? error.message : String(error));
        }).catch(function(restoreError) {
          recoveryFailed = true;
          if (viewerAbortController.signal.aborted) return;
          var recoveryMessage = 'Capacity recovery failed; reload this view: ' + String(restoreError);
          showControlError(recoveryMessage);
          updateBinaryHealth({ phase: 'error', error: recoveryMessage });
        });
      })
      .finally(function() {
        binaryCapacityPending = recoveryFailed;
        if (button) button.disabled = recoveryFailed;
      });
    return true;
  }
  // Refresh from current history after the asynchronous worker confirmation.
  // Allocate any newly added channels before publishing any replacement.
  var mainCapacity = IS_SUPERWATCH_MODE && !binaryDetailEnabled ? SUPERWATCH_MAIN_RING_CAPACITY : newCapacity;
  for (var fieldName in FIELDS) {
    if (!FIELDS.hasOwnProperty(fieldName)) continue;
    if (!prepared.rings[fieldName] || prepared.rings[fieldName].capacity !== mainCapacity) prepared.rings[fieldName] = new RingBuffer(mainCapacity);
    var source = FIELDS[fieldName].ringBuf;
    var destination = prepared.rings[fieldName];
    destination.clear();
    for (var i = Math.max(0, source.count - mainCapacity); i < source.count; i++) destination.push(source.timeAt(i), source.valueAt(i));
  }
  var visibleSpanBeforeResize = null;
  if (IS_SUPERWATCH_MODE) {
    var visibleBeforeResize = getVisibleTimeRange();
    visibleSpanBeforeResize = visibleBeforeResize.tMax - visibleBeforeResize.tMin;
    if (superwatchDefaultTimelineSpan === null) {
      superwatchTimelineCapturePending = true;
      captureSuperwatchTimelineSpanIfReady();
    }
  }
  RING_BUFFER_CAPACITY = newCapacity;
  MAX_POINTS = newCapacity;
  if (!root) {
    window.RING_BUFFER_CAPACITY = RING_BUFFER_CAPACITY;
    window.MAX_POINTS = MAX_POINTS;
  }
  var input = document.getElementById('buffer-input');
  if (input) input.value = String(newCapacity);
  for (var name in FIELDS) {
    if (!FIELDS.hasOwnProperty(name)) continue;
    FIELDS[name].ringBuf = prepared.rings[name];
  }
  prepared.committed = true;
  if (IS_SUPERWATCH_MODE) {
    if (Number.isFinite(visibleSpanBeforeResize) && visibleSpanBeforeResize > 0) {
      superwatchTimelineSpan = visibleSpanBeforeResize;
    }
  }
  updateBufferMemoryEstimate();
  _watchStructGen++;
  updateUI();
  updateWatchTable();
  drawChart();
  drawMinimap();
  scheduleViewerPreferences();
  return true;
}

function resizeRingBuffer(oldBuf, newCapacity) {
  var next = new RingBuffer(newCapacity);
  if (!oldBuf) return next;
  var start = Math.max(0, oldBuf.count - newCapacity);
  for (var i = start; i < oldBuf.count; i++) {
    next.push(oldBuf.timeAt(i), oldBuf.valueAt(i));
  }
  return next;
}

function resizeWaveformMainRings(newCapacity) {
  for (var name in FIELDS) {
    if (!FIELDS.hasOwnProperty(name) || !FIELDS[name].ringBuf ||
        FIELDS[name].ringBuf.capacity === newCapacity) continue;
    FIELDS[name].ringBuf = resizeRingBuffer(FIELDS[name].ringBuf, newCapacity);
  }
}

function bufferedChannelCount() {
  if (IS_BINARY_WAVEFORM_MODE && Array.isArray(binaryChannelNames) && binaryChannelNames.length) {
    return binaryChannelNames.length;
  }
  return Object.keys(FIELDS).length;
}

function updateBufferMemoryEstimate() {
  var estimate = document.getElementById('buffer-memory-estimate');
  if (!estimate) return;
  var requestedCapacity = Math.floor(Number(bufferInput && bufferInput.value));
  if (!Number.isFinite(requestedCapacity) || requestedCapacity < 0) requestedCapacity = RING_BUFFER_CAPACITY;
  var channels = bufferedChannelCount();
  var bytes = IS_SUPERWATCH_MODE
    ? requestedCapacity * (8 + channels * 4)
    : requestedCapacity * channels * RING_BUFFER_BYTES_PER_POINT;
  var mib = bytes / (1024 * 1024);
  var displayMib = mib < 10 ? mib.toFixed(1) : String(Math.round(mib));
  estimate.textContent = '~' + displayMib + ' MB';
  estimate.title = t('buffer_memory_tip') + ': ' + channels + ' ch x ' + requestedCapacity + ' pts';
  estimate.classList.toggle('is-high', mib >= 512);
  estimate.dataset.bytes = String(bytes);
}

// ============================================================
// Channel state model
// ============================================================
function defaultChannelState(name, color) {
  return {
    name: name,
    visible: true,
    color: color,
    yMin: null,
    yMax: null,
    yOffset: 0,
    unit: "",
    type: "number",
    size: "",
    format: "auto",
    enumValues: null,
    precision: 2,
    watchOnly: false,
    triggerEnabled: false,
    triggerLevel: 0,
    triggerEdge: "rising",
    thresholds: null
  };
}

function serializeYState(name) {
  var yState = channelYState[name];
  if (!yState) return null;
  return {
    yOffset: yState.offset || 0,
    yZoom: yState.zoom || 1,
    yAutoRange: yState.autoRange !== false,
    yMin: (yState.manualMin !== undefined) ? yState.manualMin : null,
    yMax: (yState.manualMax !== undefined) ? yState.manualMax : null
  };
}

// ============================================================
// Serialization
// ============================================================
function serializeState() {
  var channels = [];
  for (var k in FIELDS) {
    if (!FIELDS.hasOwnProperty(k)) continue;
    var meta = FIELDS[k];
    var ch = defaultChannelState(k, meta.color);
    ch.visible = meta.visible;
    ch.unit = meta.unit || "";
    ch.type = meta.type || "number";
    ch.size = (meta.size !== undefined) ? meta.size : "";
    ch.format = normalizeValueFormat(meta.format || "auto");
    if (meta.enumValues !== undefined) ch.enumValues = meta.enumValues;
    ch.precision = (meta.precision !== undefined) ? meta.precision : 2;
    ch.thresholds = normalizeThresholds(meta.thresholds);
    var yState = serializeYState(k);
    if (yState) {
      ch.yOffset = yState.yOffset;
      ch.yZoom = yState.yZoom;
      ch.yAutoRange = yState.yAutoRange;
      ch.yMin = yState.yMin;
      ch.yMax = yState.yMax;
    }
    if (meta.address !== undefined) ch.address = meta.address;
    if (meta.size !== undefined) ch.size = meta.size;
    if (meta.type !== undefined) ch.type = meta.type;
    channels.push(ch);
  }
  var state = { channels: channels };
  if (watchWorkspace) state.workspace = JSON.parse(JSON.stringify(watchWorkspace));
  state.splitChannel = splitChannelName;
  state.globalYView = {
    zoom: globalYView.zoom,
    offset: globalYView.offset,
    autoRange: globalYView.autoRange !== false,
    manualMin: globalYView.manualMin,
    manualMax: globalYView.manualMax
  };
  state.bufferPoints = RING_BUFFER_CAPACITY;
  state.watchColumns = JSON.parse(JSON.stringify(watchColumnState));
  state.triggerSettings = {
    source: triggerSettings.source,
    edge: triggerSettings.edge,
    level: triggerSettings.level,
    mode: triggerSettings.mode,
    preTrigger: triggerSettings.preTriggerSamples
  };
  if (typeof PARSER_MODE !== 'undefined') state.parserMode = PARSER_MODE;
  state.csvExport = {
    includeTimestamp: true,
    delimiter: ',',
    filename: 'jscope_export.csv'
  };
  if (typeof FIRMWARE_HASH !== 'undefined') state.firmwareHash = FIRMWARE_HASH;
  return state;
}

function deserializeState(json) {
  try {
    var state = (typeof json === 'string') ? JSON.parse(json) : json;
    if (!state || !state.channels) return false;
    if (state.workspace) dispatchWorkspaceEvent(new CustomEvent('mklink:workspace-import', { detail: state.workspace }));
    globalYView = { zoom: 1, offset: 0, autoRange: true, manualMin: null, manualMax: null };
    splitChannelName = null;
    for (var i = 0; i < state.channels.length; i++) {
      var ch = state.channels[i];
      if (!ch.name) continue;
      if (FIELDS[ch.name]) {
        FIELDS[ch.name].color = ch.color || FIELDS[ch.name].color;
        FIELDS[ch.name].visible = (ch.visible !== undefined) ? ch.visible : FIELDS[ch.name].visible;
        FIELDS[ch.name].unit = ch.unit || FIELDS[ch.name].unit || "";
        FIELDS[ch.name].type = ch.type || FIELDS[ch.name].type || "number";
        FIELDS[ch.name].size = (ch.size !== undefined) ? ch.size : FIELDS[ch.name].size;
        FIELDS[ch.name].format = normalizeValueFormat(ch.format || FIELDS[ch.name].format || "auto");
        if (ch.enumValues !== undefined) FIELDS[ch.name].enumValues = ch.enumValues;
        FIELDS[ch.name].precision = (ch.precision !== undefined) ? ch.precision : FIELDS[ch.name].precision;
        FIELDS[ch.name].thresholds = normalizeThresholds(ch.thresholds);
        if (ch.address !== undefined) FIELDS[ch.name].address = ch.address;
        if (ch.size !== undefined) FIELDS[ch.name].size = ch.size;
        if (ch.type !== undefined) FIELDS[ch.name].type = ch.type;
        if (ch.yZoom !== undefined || ch.yOffset !== undefined || ch.yAutoRange !== undefined || ch.yMin !== undefined || ch.yMax !== undefined) {
          channelYState[ch.name] = {
            zoom: ch.yZoom || 1,
            offset: ch.yOffset || 0,
            autoRange: ch.yAutoRange !== false,
            manualMin: parseNullableNumber(ch.yMin),
            manualMax: parseNullableNumber(ch.yMax)
          };
        }
      }
    }
    if (IS_SUPERWATCH_MODE && state.splitChannel && FIELDS[state.splitChannel] &&
        FIELDS[state.splitChannel].visible && visibleChartChannelNames().length >= 2) {
      splitChannelName = state.splitChannel;
    }
    if (state.globalYView) {
      globalYView.zoom = state.globalYView.zoom || 1;
      globalYView.offset = state.globalYView.offset || 0;
      if (state.globalYView.autoRange === false) {
        setManualSharedYRange(
          parseNullableNumber(state.globalYView.manualMin),
          parseNullableNumber(state.globalYView.manualMax)
        );
      }
    }
    if (state.bufferPoints !== undefined) {
      setBufferCapacity(state.bufferPoints);
    }
    if (state.watchColumns) {
      for (var colKey in state.watchColumns) {
        if (!state.watchColumns.hasOwnProperty(colKey)) continue;
        if (!watchColumnState[colKey]) watchColumnState[colKey] = {};
        if (state.watchColumns[colKey].width !== undefined) watchColumnState[colKey].width = state.watchColumns[colKey].width;
        if (state.watchColumns[colKey].visible !== undefined) watchColumnState[colKey].visible = state.watchColumns[colKey].visible;
      }
    }
    if (state.triggerSettings) {
      triggerSettings.source = state.triggerSettings.source || '';
      triggerSettings.edge = state.triggerSettings.edge || 'rising';
      triggerSettings.level = (state.triggerSettings.level !== undefined) ? state.triggerSettings.level : 0;
      triggerSettings.mode = state.triggerSettings.mode || 'auto';
      var preTrigger = state.triggerSettings.preTrigger;
      triggerSettings.preTriggerSamples = validPreTriggerSamples(preTrigger) ? preTrigger : 1000;
      var srcSel = document.getElementById('trigger-source');
      if (srcSel) srcSel.value = triggerSettings.source;
      var edgeSel = document.getElementById('trigger-edge');
      if (edgeSel) edgeSel.value = triggerSettings.edge;
      var levelInput = document.getElementById('trigger-level');
      if (levelInput) levelInput.value = triggerSettings.level;
      var modeSel = document.getElementById('trigger-mode');
      if (modeSel) modeSel.value = triggerSettings.mode;
      var pretrigInput = document.getElementById('trigger-pretrig');
      if (pretrigInput) pretrigInput.value = triggerSettings.preTriggerSamples;
    }
    if (state.csvExport) {
      window._csvExportConfig = state.csvExport;
    }
    updateUI();
    _watchStructGen++;
    updateWatchTable();
    drawChart();
    return true;
  } catch(e) {
    return false;
  }
}

// ============================================================
// CSV/PNG export
// ============================================================
function csvHeader(name, unit) {
  var label=signalLabel(name);
  var text=(label === name ? name : label+' ['+name+']')+(unit ? ' ('+unit+')' : '');
  return /[,;"\n\r]/.test(text) ? '"'+text.replace(/"/g,'""')+'"' : text;
}
function exportCSV() {
  if (IS_SUPERWATCH_MODE && binaryHistoryRequester && !singleTriggerCaptureFrozen) {
    if (!binaryExportPending) {
      binaryExportPending = true;
      binaryHistoryRequester();
    }
    return;
  }
  var names = sortedFieldNames();
  if (names.length === 0) return;
  var csvCfg = window._csvExportConfig || { includeTimestamp: true, delimiter: ',', filename: 'jscope_export.csv' };
  var delim = csvCfg.delimiter || ',';
  var headers = [];
  if (csvCfg.includeTimestamp !== false) headers.push('timestamp');
  for (var i = 0; i < names.length; i++) {
    var ch = FIELDS[names[i]];
    headers.push(csvHeader(names[i], ch.unit));
  }
  var rows = [headers.join(delim)];

  // Collect all points per channel with index tracking for O(n) merge
  var channelArrays = [];
  var allTimes = [];
  for (var ni = 0; ni < names.length; ni++) {
    var pts = FIELDS[names[ni]].ringBuf.toArray();
    var timeValPairs = [];
    for (var pi = 0; pi < pts.length; pi++) {
      timeValPairs.push(pts[pi]);
      allTimes.push(pts[pi].t);
    }
    channelArrays.push(timeValPairs);
  }

  // Sort all unique timestamps and merge using per-channel binary search
  allTimes.sort(function(a, b) { return a - b; });
  var sortedTimes = [];
  for (var i = 0; i < allTimes.length; i++) {
    if (i === 0 || Math.abs(allTimes[i] - allTimes[i - 1]) > 1e-9) {
      sortedTimes.push(allTimes[i]);
    }
  }

  for (var ti = 0; ti < sortedTimes.length; ti++) {
    var t = sortedTimes[ti];
    var row = [];
    if (csvCfg.includeTimestamp !== false) row.push(t.toFixed(6));
    for (var ni = 0; ni < names.length; ni++) {
      var pts = channelArrays[ni];
      var val = '';
      // Find nearest point within half-sample tolerance
      var lo = 0, hi = pts.length - 1, best = -1, bestDist = Infinity;
      while (lo <= hi) {
        var mid = (lo + hi) >> 1;
        var d = Math.abs(pts[mid].t - t);
        if (d < bestDist) { bestDist = d; best = mid; }
        if (pts[mid].t < t) lo = mid + 1;
        else hi = mid - 1;
      }
      if (best >= 0 && bestDist < 0.5) {
        val = pts[best].y.toFixed(
          (FIELDS[names[ni]].precision !== undefined) ? FIELDS[names[ni]].precision : 4
        );
      }
      row.push(val);
    }
    rows.push(row.join(delim));
  }

  var csvContent = rows.join('\n');
  saveTextContent(
    csvCfg.filename || 'jscope_export.csv',
    csvContent,
    'text/csv;charset=utf-8;'
  );
}

function exportBinaryHistorySnapshot(snapshot) {
  if (!IS_SUPERWATCH_MODE || !binaryExportPending || !snapshot) return false;
  binaryExportPending = false;
  var times = new Float64Array(snapshot.times);
  var values = new Float32Array(snapshot.values);
  if (snapshot.channelCount !== binaryChannelNames.length ||
      values.length !== snapshot.itemCount * snapshot.channelCount ||
      times.length !== snapshot.itemCount) return false;
  var csvCfg = window._csvExportConfig || { includeTimestamp: true, delimiter: ',', filename: 'jscope_export.csv' };
  var delim = csvCfg.delimiter || ',';
  var names = sortedFieldNames();
  var headers = [];
  if (csvCfg.includeTimestamp !== false) headers.push('timestamp');
  for (var nameIndex = 0; nameIndex < names.length; nameIndex++) {
    var field = FIELDS[names[nameIndex]];
    headers.push(csvHeader(names[nameIndex], field.unit));
  }
  var rows = new Array(snapshot.itemCount + 1);
  rows[0] = headers.join(delim);
  var originSeconds = binaryTimeOrigin !== null
    ? binaryTimeOrigin
    : (times.length ? times[0] / 1000 : 0);
  for (var sample = 0; sample < snapshot.itemCount; sample++) {
    var row = [];
    if (csvCfg.includeTimestamp !== false) row.push((times[sample] / 1000 - originSeconds).toFixed(6));
    for (var column = 0; column < names.length; column++) {
      var channel = binaryChannelIndex[names[column]];
      var value = channel === undefined ? NaN : values[sample * snapshot.channelCount + channel];
      row.push(Number.isFinite(value) ? value.toFixed(
        FIELDS[names[column]].precision !== undefined ? FIELDS[names[column]].precision : 4
      ) : '');
    }
    rows[sample + 1] = row.join(delim);
  }
  saveTextContent(csvCfg.filename || 'jscope_export.csv', rows.join('\n'), 'text/csv;charset=utf-8;');
  return true;
}

function exportPNG() {
  drawChart();
  try {
    var dataURL = canvas.toDataURL('image/png');
    var bytes = Uint8Array.from(atob(dataURL.split(',')[1]), function(c) { return c.charCodeAt(0); });
    var blob = new Blob([bytes], { type: 'image/png' });
    if (typeof window.__MKLINK_SAVE_BLOB__ === 'function') {
      return Promise.resolve(window.__MKLINK_SAVE_BLOB__('waveform-chart.png', blob)).then(function(saved) {
        return { saved: saved !== false, filename: 'waveform-chart.png', bytes: blob.size, mime: blob.type };
      }).catch(function(error) {
        showControlError('Save failed: ' + error.message);
        throw error;
      });
    } else {
      var url = URL.createObjectURL(blob);
      var a = document.createElement('a');
      a.href = url; a.download = 'waveform-chart.png';
      document.body.appendChild(a); a.click(); a.remove();
      setTimeout(function() { URL.revokeObjectURL(url); }, 1000);
      return Promise.resolve({ saved: true, filename: 'waveform-chart.png', bytes: blob.size, mime: blob.type });
    }
  } catch (error) { showControlError('Save failed: ' + error.message); return Promise.reject(error); }
}

// ============================================================
// Data processing (with RingBuffer + batch optimization)
// ============================================================
var updatePending = false;
var renderGeneration = 0;
var swTimeOrigin = null; // SuperWatch mode: subtract first _t so axis starts at 0
function processPoint(point) {
  if (paused) return;
  var pointRenderGeneration = renderGeneration;
  var elapsed = point._t || (performance.now() / 1000);
  var t;
  if (IS_SUPERWATCH_MODE && point._t !== undefined) {
    var rawT = Number(point._t);
    if (!Number.isFinite(rawT)) rawT = 0;
    // Reset origin on backward jump (server restart) or first sample
    if (swTimeOrigin === null || rawT < swTimeOrigin - 1) {
      swTimeOrigin = rawT;
      // Clear ring buffers to avoid mixing old/new time bases
      for (var ck in FIELDS) { if (FIELDS[ck].ringBuf) FIELDS[ck].ringBuf.clear(); }
    }
    t = rawT - swTimeOrigin;
  } else {
    if (!tStart) tStart = elapsed;
    t = elapsed - tStart;
  }
  var capturePoint = {};
  for (var pk in point) {
    if (!point.hasOwnProperty(pk)) continue;
    capturePoint[pk] = point[pk];
  }
  capturePoint._viewT = t;
  if (!checkTrigger(capturePoint)) return;

  var fieldKeys = [];
  for (var k in point) {
    if (!point.hasOwnProperty(k) || k[0] === '_') continue;
    fieldKeys.push(k);
  }

  // Batch optimization for multi-channel sampling (Task 7I)
  // Collect all new fields in one pass before creating ring buffers
  for (var fi = 0; fi < fieldKeys.length; fi++) {
    var k = fieldKeys[fi];
    var v = point[k];
    if (!FIELDS[k]) {
      if (_removedChannels[k]) continue; // Skip explicitly removed channels
      if (!CHANNEL_METADATA[k]) continue; // Only auto-create registered channels
      if (colorIdx >= MAX_CHANNELS) continue; // Enforce channel limit
      FIELDS[k] = {
        color: channelDefaultColor(k, COLORS[colorIdx % COLORS.length]),
        ringBuf: new RingBuffer(waveformMainRingCapacity()),
        visible: true,
        unit: "",
        type: "number",
        size: "",
        format: "auto",
        enumValues: null,
        precision: 2,
        thresholds: null
      };
      markFieldOrderDirty();
      if (CHANNEL_METADATA[k]) {
        if (CHANNEL_METADATA[k].type !== undefined) FIELDS[k].type = CHANNEL_METADATA[k].type;
        if (CHANNEL_METADATA[k].size !== undefined) FIELDS[k].size = CHANNEL_METADATA[k].size;
        if (CHANNEL_METADATA[k].unit !== undefined) FIELDS[k].unit = CHANNEL_METADATA[k].unit;
        if (CHANNEL_METADATA[k].format !== undefined) FIELDS[k].format = normalizeValueFormat(CHANNEL_METADATA[k].format);
        if (CHANNEL_METADATA[k].enumValues !== undefined) FIELDS[k].enumValues = CHANNEL_METADATA[k].enumValues;
      }
      colorIdx++;
      _watchStructGen++;
    }
    var m = FIELDS[k];
    v = Number(v);
    if (!Number.isFinite(v)) continue;
    m.ringBuf.push(t, v);
  }

  // Raw log
  appendRawLogLine(JSON.stringify(point));

  updateTriggerSourceOptions();
  if (point._t) {
    var previousInterval = estimatedInterval;
    var previousTime = window._lastSampleTime || 0;
    if (previousTime > 0 && point._t > previousTime) {
      var dt = point._t - previousTime;
      estimatedInterval = previousInterval > 0 ? previousInterval * 0.8 + dt * 0.2 : dt;
      estimatedRate = estimatedInterval > 0 ? 1 / estimatedInterval : 0;
      updateSampleRateBadge(estimatedInterval, estimatedRate);
    }
    window._lastSampleTime = point._t;
  }

  if (!updatePending) {
    updatePending = true;
    requestAnimationFrame(function() {
      try {
        if (paused || pointRenderGeneration !== renderGeneration) return;
        drawChart();
        drawMinimap();
        updateUI();
        updateWatchTable();
      } catch (err) {
        console.error("RTT render error:", err);
      } finally {
        updatePending = false;
      }
    });
  }
}

function setHiddenChannels(names, replay) {
  if (replaySession && !replay) return;
  hiddenChannelNames = {};
  if (Array.isArray(names)) {
    for (var i = 0; i < names.length; i++) hiddenChannelNames[String(names[i])] = true;
  }
  for (var name in FIELDS) {
    if (!FIELDS.hasOwnProperty(name)) continue;
    FIELDS[name].visible = !hiddenChannelNames[name] && (!signalSubset || signalSubset.has(name));
  }
  updateWatchTable();
  updateChartLegend();
  drawChart();
  drawMinimap();
}

function removeArraySnapshotField() {
  if (!arraySnapshotName) return;
  var name = arraySnapshotName;
  if (FIELDS[name] && FIELDS[name].isArraySnapshot) {
    if (FIELDS[name].ringBuf) FIELDS[name].ringBuf.clear();
    delete FIELDS[name];
    delete CHANNEL_METADATA[name];
    markFieldOrderDirty();
    _watchStructGen++;
  }
  arraySnapshotName = null;
  if (splitChannelName === name) clearSplitChannel();
}

function setArraySnapshot(snapshot) {
  if (replaySession) return;
  if (!IS_SUPERWATCH_MODE) return false;
  if (!snapshot || !snapshot.name || !Array.isArray(snapshot.values)) {
    removeArraySnapshotField();
    updateChartLegend();
    drawChart();
    drawMinimap();
    updateWatchTable();
    return true;
  }
  var name = String(snapshot.name);
  var values = snapshot.values.map(Number).filter(Number.isFinite);
  if (!values.length) return false;
  if (arraySnapshotName && arraySnapshotName !== name) removeArraySnapshotField();
  var field = FIELDS[name];
  if (field && !field.isArraySnapshot) return false;
  var sequence = Number(snapshot.sequence) || 0;
  if (field && field.isArraySnapshot && field.arraySequence === sequence &&
      field.arrayStartIndex === (Number(snapshot.start_index) || 0) &&
      field.arrayValues && field.arrayValues.length === values.length) return false;
  if (!field) {
    field = FIELDS[name] = {
      color: channelDefaultColor(name, COLORS[colorIdx % COLORS.length]),
      ringBuf: new RingBuffer(2),
      visible: !hiddenChannelNames[name] && (!signalSubset || signalSubset.has(name)),
      unit: '',
      type: String(snapshot.type_name || 'array') + '[]',
      size: snapshot.element_size || '',
      format: 'auto',
      enumValues: null,
      precision: 2,
      thresholds: null,
      isArraySnapshot: true,
      arrayValues: values,
      arrayStartIndex: Number(snapshot.start_index) || 0,
      arraySequence: sequence,
    };
    colorIdx++;
    markFieldOrderDirty();
    _watchStructGen++;
  } else {
    field.arrayValues = values;
    field.arrayStartIndex = Number(snapshot.start_index) || 0;
    field.arraySequence = sequence;
  }
  field.type = String(snapshot.type_name || field.type || 'array') + '[]';
  field.size = snapshot.element_size || field.size || '';
  field.ringBuf.clear();
  field.ringBuf.push(Number(snapshot.timestamp_us || Date.now() * 1000) / 1000000, values[values.length - 1]);
  arraySnapshotName = name;
  CHANNEL_METADATA[name] = { source: 'array-snapshot', type: field.type, size: field.size };
  updateUI();
  updateChartLegend();
  drawChart();
  drawMinimap();
  updateWatchTable();
  return true;
}

// Binary waveform bridge. SuperWatch history remains in the Worker; the main
// thread receives summaries and bounded render envelopes. VOFA still accepts
// transferable sample-major Float32 batches directly.
var binaryChannelNames = [];
var binaryChannelSignature = null;
var binaryTimeOrigin = null;
var superwatchWriteEvents = [];
var superwatchLastWriteEvent = 0;
var binaryLastTimestamp = null;
var binaryLastSequence = null;
var binaryLastDetailSequence = null;
var binaryEnvelope = null;
var binaryBufferStart = null;
var binaryBufferEnd = null;
var binaryBufferedSamples = 0;
var binaryHistoryRequester = null;
var binaryDetailRequester = null;
var binaryVisibleRangeRequester = null;
var binaryVisibleRangeRequestCount = 0;
var binaryDetailEnabled = false;
var binaryExportPending = false;
var binaryChannelIndex = {};
var binaryLastUiPaint = -Infinity;
var arraySnapshotName = null;
var BINARY_RATE_WINDOW_NS = 500000000n;
var binaryRateWindowStartNs = null;
var binaryRateLastTimestampNs = null;
var binaryRateSampleIntervals = 0;
var frozenFullTimeRange = null;
var frozenSharedYRange = null;
var binaryFreezeRequester = null;

function setBinaryFreezeRequester(requester) {
  binaryFreezeRequester = typeof requester === 'function' ? requester : null;
}

function resetBinarySampleRate() {
  if (!IS_SUPERWATCH_MODE) return;
  binaryRateWindowStartNs = null;
  binaryRateLastTimestampNs = null;
  binaryRateSampleIntervals = 0;
  estimatedInterval = 0;
  estimatedRate = 0;
  updateSampleRateBadge(undefined, undefined, false);
}

function updateBinarySampleRate(batch) {
  if (!IS_SUPERWATCH_MODE || typeof batch.timestampNs !== 'bigint') return;
  var timestampNs = batch.timestampNs;
  if (binaryRateLastTimestampNs === null || timestampNs <= binaryRateLastTimestampNs) {
    binaryRateWindowStartNs = timestampNs;
    binaryRateLastTimestampNs = timestampNs;
    binaryRateSampleIntervals = 0;
    return;
  }
  if (binaryRateWindowStartNs === null) binaryRateWindowStartNs = binaryRateLastTimestampNs;
  binaryRateSampleIntervals += batch.itemCount;
  binaryRateLastTimestampNs = timestampNs;
  var elapsedNs = timestampNs - binaryRateWindowStartNs;
  if (elapsedNs < BINARY_RATE_WINDOW_NS) return;
  var rate = binaryRateSampleIntervals * 1000000000 / Number(elapsedNs);
  if (Number.isFinite(rate) && rate > 0) {
    updateSampleRateBadge(1 / rate, rate, false);
  }
  binaryRateWindowStartNs = timestampNs;
  binaryRateSampleIntervals = 0;
}

function clearFrozenView() {
  if (frozenFullTimeRange && binaryFreezeRequester) binaryFreezeRequester(false);
  frozenFullTimeRange = null;
  frozenSharedYRange = null;
}

function freezeRenderedView() {
  if (!IS_SUPERWATCH_MODE) return false;
  if (frozenFullTimeRange) return true;
  var hasData = binaryEnvelope !== null;
  if (!hasData) {
    for (var name in FIELDS) {
      if (FIELDS[name].ringBuf && FIELDS[name].ringBuf.count >= 2) {
        hasData = true;
        break;
      }
    }
  }
  if (!hasData) return false;
  frozenFullTimeRange = computeFullTimeRange();
  frozenSharedYRange = getSharedYRange();
  if (binaryFreezeRequester) binaryFreezeRequester(true);
  return true;
}

function discardPausedBinarySnapshot() {
  binaryEnvelope = null;
  updateSampleTimingStatus();
  for (var channel = 0; channel < binaryChannelNames.length; channel++) {
    var field = FIELDS[binaryChannelNames[channel]];
    if (field && field.ringBuf) field.ringBuf.clear();
  }
}

function configureBinaryChannels(channels, continuing) {
  if (!IS_BINARY_WAVEFORM_MODE || !Array.isArray(channels)) return;
  if (replaySession) { replayLiveChannels = channels; return; }
  replayLiveChannels = channels;
  var metadata = {};
  var nextNames = [];
  var signatureRows = [];
  for (var i = 0; i < channels.length; i++) {
    var channel = channels[i] || {};
    var name = channel.name || String(channel.addr !== undefined ? channel.addr : i);
    nextNames.push(name);
    metadata[name] = {
      type: channel.type || 'float',
      size: channel.size || 4,
      address: channel.addr,
      unit: channel.unit || ''
    };
    signatureRows.push([
      name, metadata[name].type, metadata[name].size,
      metadata[name].address, metadata[name].unit
    ]);
  }
  var nextSignature = JSON.stringify(signatureRows);
  if (nextSignature === binaryChannelSignature) return;
  // Summaries carry the same metadata on each frame. Save only before replacing channels.
  if (binaryChannelNames.length) saveViewerPreferences();

  if (continuing && IS_SUPERWATCH_MODE) {
    nextNames.forEach(function(name) { delete _removedChannels[name]; });
    binaryChannelNames = nextNames;
    workspaceFieldOrder = null;
    binaryChannelIndex = Object.fromEntries(nextNames.map(function(name, i) { return [name, i]; }));
    binaryChannelSignature = nextSignature;
    binaryEnvelope = null;
    applyChannelMetadata(metadata, true);
    updateTriggerSourceOptions();
    updateChartLegend();
    requestBinaryVisibleRangeAfterTimelineChange();
    return;
  }
  // VOFA channel status is a complete ordered snapshot. Replace it in one
  // synchronous step so a same-count rename cannot leave stale rings or
  // metadata paired with the new binary column order.
  for (var oldName in FIELDS) {
    if (!FIELDS.hasOwnProperty(oldName)) continue;
    if (FIELDS[oldName].isArraySnapshot) continue;
    if (FIELDS[oldName].ringBuf) FIELDS[oldName].ringBuf.clear();
    delete FIELDS[oldName];
  }
  for (var metadataName in CHANNEL_METADATA) {
    if (CHANNEL_METADATA.hasOwnProperty(metadataName)) {
      delete CHANNEL_METADATA[metadataName];
    }
  }
  markFieldOrderDirty();
  _watchStructGen++;
  channelYState = {};
  _inspectCache = {};
  _expandedRows = {};
  _watchWrittenValues = {};
  _removedChannels = {};
  selectedChannel = null;
  splitChannelName = null;
  resetTimelineView();
  hoverProbe.active = false;

  triggerSettings.enabled = false;
  triggerSettings.source = '';
  resetTrigger();
  var triggerEnable = document.getElementById('trigger-enable-btn');
  if (triggerEnable) triggerEnable.classList.remove('active');
  var triggerSource = document.getElementById('trigger-source');
  if (triggerSource) triggerSource.value = '';

  cursorState.enabled = false;
  cursorState.levels.clear();
  cursorState.levelPanel = null;
  cursorState.a = null;
  cursorState.b = null;
  cursorState.dragging = null;
  cursorReadout.textContent = '';
  if (cursorMeasurePanel) cursorMeasurePanel.style.display = 'none';
  var cursorToggle = document.getElementById('btn-cursor-toggle');
  if (cursorToggle) cursorToggle.classList.remove('active');
  var cursorMode = document.getElementById('btn-cursor-mode');
  if (cursorMode) cursorMode.style.display = 'none';

  binaryChannelNames = nextNames;
  workspaceFieldOrder = null;
  binaryChannelIndex = {};
  for (var channelIndex = 0; channelIndex < nextNames.length; channelIndex++) {
    binaryChannelIndex[nextNames[channelIndex]] = channelIndex;
  }
  binaryChannelSignature = nextSignature;
  binaryTimeOrigin = null;
  binaryLastTimestamp = null;
  binaryLastSequence = null;
  binaryLastDetailSequence = null;
  binaryEnvelope = null;
  updateSampleTimingStatus();
  binaryBufferStart = null;
  binaryBufferEnd = null;
  binaryBufferedSamples = 0;
  binaryLastUiPaint = -Infinity;
  resetBinarySampleRate();
  applyChannelMetadata(metadata, false);
  restoreChannelPreferences();
  setHiddenChannels(Object.keys(hiddenChannelNames));
  updateTriggerSourceOptions();
  if (IS_SUPERWATCH_MODE && viewerPreferences?.triggerSettings?.source && FIELDS[viewerPreferences.triggerSettings.source]) {
    triggerSettings.source = viewerPreferences.triggerSettings.source;
    document.getElementById('trigger-source').value = triggerSettings.source;
  }
  updateChartLegend();
  updateBufferMemoryEstimate();
}

function acceptBinaryBatch(batch, channels) {
  if (replaySession) return false;
  if (!IS_BINARY_WAVEFORM_MODE || !batch || batch.layout !== 'sample-major-float32') return false;
  if (singleTriggerCaptureFrozen) return true;
  if (channels) configureBinaryChannels(channels);
  if (!binaryChannelNames.length || batch.channelCount !== binaryChannelNames.length) return false;
  var previousSequence = IS_SUPERWATCH_MODE ? binaryLastDetailSequence : binaryLastSequence;
  if (previousSequence !== null && batch.sequence <= previousSequence) return false;
  var values = new Float32Array(batch.values);
  if (values.length !== batch.itemCount * batch.channelCount) return false;
  if (!batch.times || batch.times.byteLength !== batch.itemCount * 8) return false;
  var times = new Float64Array(batch.times);
  var previousTimeMs = -Infinity;
  for (var validateIndex = 0; validateIndex < times.length; validateIndex++) {
    if (!Number.isFinite(times[validateIndex]) || times[validateIndex] <= previousTimeMs) return false;
    previousTimeMs = times[validateIndex];
  }
  if (!times.length) return false;

  // SuperWatch full batches are requested only while trigger detail is active.
  // Temporarily restore full main-thread history for trigger evaluation.
  if (IS_SUPERWATCH_MODE) {
    binaryDetailEnabled = true;
    resizeWaveformMainRings(RING_BUFFER_CAPACITY);
  }

  var summaryAlreadyAccepted = IS_SUPERWATCH_MODE && binaryLastSequence === batch.sequence;
  if (IS_SUPERWATCH_MODE) {
    binaryLastDetailSequence = batch.sequence;
    if (binaryLastSequence === null || batch.sequence > binaryLastSequence) {
      binaryLastSequence = batch.sequence;
    }
  } else binaryLastSequence = batch.sequence;
  binaryLastTimestamp = times[times.length - 1] / 1000;
  if (!summaryAlreadyAccepted) updateBinarySampleRate(batch);
  if (IS_SUPERWATCH_MODE && paused) return true;

  if (binaryTimeOrigin === null) binaryTimeOrigin = times[0] / 1000;
  for (var sample = 0; sample < batch.itemCount; sample++) {
    var sampleSeconds = times[sample] / 1000;
    var viewTime = sampleSeconds - binaryTimeOrigin;
    var capture = null;
    if (triggerSettings.enabled) {
      capture = { _t: sampleSeconds, _viewT: viewTime };
      for (var captureChannel = 0; captureChannel < batch.channelCount; captureChannel++) {
        capture[binaryChannelNames[captureChannel]] = values[sample * batch.channelCount + captureChannel];
      }
      if (!checkTrigger(capture)) {
        if (singleTriggerCaptureFrozen) return true;
        continue;
      }
    }
    for (var channelIndex = 0; channelIndex < batch.channelCount; channelIndex++) {
      var name = binaryChannelNames[channelIndex];
      var field = FIELDS[name];
      if (!field || !field.ringBuf) continue;
      field.ringBuf.push(viewTime, values[sample * batch.channelCount + channelIndex]);
    }
  }
  captureSuperwatchTimelineSpanIfReady();
  if (IS_SUPERWATCH_MODE) appendBinaryRawSamples(times, values, batch.itemCount, batch.channelCount);
  else appendRawLogLine('[binary] seq=' + String(batch.sequence) + ' samples=' + batch.itemCount);
  return true;
}

function acceptBinarySummary(summary, channels) {
  if (replaySession) return false;
  if (!IS_SUPERWATCH_MODE || !summary) return false;
  if (singleTriggerCaptureFrozen) return true;
  if (channels) configureBinaryChannels(channels);
  if (!binaryChannelNames.length || summary.channelCount !== binaryChannelNames.length) return false;
  if (binaryLastSequence !== null && summary.sequence <= binaryLastSequence) return false;
  var values = summary.exactLatestValues || new Float32Array(summary.latestValues);
  if (values.length !== summary.channelCount || !Number.isFinite(summary.latestTimeMs)) return false;
  for (var channel = 0; channel < values.length; channel++) {
    if (!Number.isFinite(values[channel])) return false;
  }
  if (!Number.isFinite(summary.bufferStartMs) || !Number.isFinite(summary.bufferEndMs) ||
      summary.bufferEndMs < summary.bufferStartMs) return false;

  if (!binaryDetailEnabled) resizeWaveformMainRings(SUPERWATCH_MAIN_RING_CAPACITY);

  binaryLastSequence = summary.sequence;
  binaryLastTimestamp = summary.latestTimeMs / 1000;
  binaryBufferStart = summary.bufferStartMs / 1000;
  binaryBufferEnd = summary.bufferEndMs / 1000;
  binaryBufferedSamples = Math.max(0, Math.floor(Number(summary.bufferedItemCount) || 0));
  if (binaryTimeOrigin === null) binaryTimeOrigin = binaryBufferStart;
  updateBinarySampleRate({
    timestampNs: summary.timestampNs,
    itemCount: summary.collectedItemCount
  });

  var viewTime = summary.latestTimeMs / 1000 - binaryTimeOrigin;
  for (var index = 0; index < summary.channelCount; index++) {
    var field = FIELDS[binaryChannelNames[index]];
    if (!field || !field.ringBuf) continue;
    // The main thread retains only the latest row. Full history lives in the Worker.
    field.ringBuf.clear();
    field.ringBuf.push(viewTime, values[index]);
  }
  captureSuperwatchTimelineSpanIfReady();
  return true;
}

function setBinaryHistoryRequester(requester) {
  binaryHistoryRequester = typeof requester === 'function' ? requester : null;
}

function setBinaryDetailRequester(requester) {
  binaryDetailRequester = typeof requester === 'function' ? requester : null;
}

function setBinaryVisibleRangeRequester(requester) {
  binaryVisibleRangeRequester = typeof requester === 'function' ? requester : null;
}

function requestBinaryVisibleRangeAfterTimelineChange() {
  if (replaySession) { replaySession.control('inspect'); return; }
  if (IS_SUPERWATCH_MODE && collectionState !== 'running' && binaryVisibleRangeRequester) {
    binaryVisibleRangeRequestCount++;
    canvas.dataset.binaryVisibleRangeRequests = String(binaryVisibleRangeRequestCount);
    binaryVisibleRangeRequester();
  }
}

function requestBinaryDetail(enabled) {
  binaryDetailEnabled = !!enabled;
  if (IS_SUPERWATCH_MODE && binaryDetailRequester) binaryDetailRequester(binaryDetailEnabled);
  if (IS_SUPERWATCH_MODE && !singleTriggerCaptureFrozen) {
    resizeWaveformMainRings(binaryDetailEnabled ? RING_BUFFER_CAPACITY : SUPERWATCH_MAIN_RING_CAPACITY);
  }
}

function getBinaryStorageDiagnostics() {
  var mainRingCapacity = 0;
  var mainRingMaxCount = 0;
  for (var name in FIELDS) {
    if (!FIELDS.hasOwnProperty(name) || !FIELDS[name].ringBuf) continue;
    mainRingCapacity = Math.max(mainRingCapacity, Number(FIELDS[name].ringBuf.capacity) || 0);
    mainRingMaxCount = Math.max(mainRingMaxCount, Number(FIELDS[name].ringBuf.count) || 0);
  }
  return {
    historyOwner: IS_SUPERWATCH_MODE ? 'worker' : 'main-thread',
    workerCapacity: IS_SUPERWATCH_MODE ? RING_BUFFER_CAPACITY : 0,
    workerBufferedSamples: IS_SUPERWATCH_MODE ? binaryBufferedSamples : 0,
    mainRingCapacity: mainRingCapacity,
    mainRingMaxCount: mainRingMaxCount,
    bufferStart: binaryBufferStart,
    bufferEnd: binaryBufferEnd,
    detailEnabled: binaryDetailEnabled
  };
}

function getBinaryVisibleRange() {
  if (!IS_BINARY_WAVEFORM_MODE || binaryTimeOrigin === null || singleTriggerCaptureFrozen) return null;
  var range = getVisibleTimeRange();
  var pixelWidth = Math.max(1, Math.floor(canvas.clientWidth || 1));
  return {
    start: (binaryTimeOrigin + range.tMin) * 1000,
    end: (binaryTimeOrigin + range.tMax) * 1000,
    pixelWidth: pixelWidth,
    gapThresholdMs: IS_SUPERWATCH_MODE ? Math.max(0.02, currentInterval * 2000) : undefined
  };
}

function formatSampleInterval(ms) {
  if (!Number.isFinite(ms)) return '—';
  var scale = ms < 1 ? 1000 : ms < 1000 ? 1 : 0.001;
  return Number((ms * scale).toFixed(3)) + (ms < 1 ? ' µs' : ms < 1000 ? ' ms' : ' s');
}

function updateSampleTimingStatus() {
  if (!IS_SUPERWATCH_MODE) return;
  var host = document.getElementById('sample-timing-status');
  if (!host) return;
  var timing = binaryEnvelope && binaryEnvelope.sampleTiming;
  document.getElementById('sample-interval-max').textContent = timing && timing.maxIntervalMs !== null ? formatSampleInterval(timing.maxIntervalMs) : '—';
  document.getElementById('sample-gap-threshold').textContent = formatSampleInterval(timing ? timing.thresholdMs : Math.max(0.02, currentInterval * 2000));
  document.getElementById('sample-gap-count').textContent = timing ? String(timing.gapCount) : '—';
  host.classList.toggle('has-gaps', !!timing && timing.gapCount > 0);
  host.dataset.gapCount = timing ? String(timing.gapCount) : '';
}

function parseBinaryEnvelope(envelope) {
  if (!envelope || envelope.mode !== 'min-max-v1' ||
      envelope.timestampKind !== 'sample-milliseconds' ||
      envelope.channelCount !== binaryChannelNames.length ||
      envelope.pointCount > 2 * envelope.pixelWidth * envelope.channelCount) return null;
  var times = new Float64Array(envelope.times);
  var timeIndices = new Uint32Array(envelope.timeIndices);
  var values = envelope.replay ? new Float64Array(envelope.values) : new Float32Array(envelope.values);
  var offsets = new Uint32Array(envelope.channelOffsets);
  if (timeIndices.length !== envelope.pointCount || values.length !== envelope.pointCount ||
      offsets.length !== envelope.channelCount + 1 || offsets[0] !== 0 ||
      offsets[offsets.length - 1] !== envelope.pointCount) return null;
  for (var channel = 0; channel < envelope.channelCount; channel++) {
    if (offsets[channel] > offsets[channel + 1]) return null;
  }
  for (var point = 0; point < envelope.pointCount; point++) {
    if (timeIndices[point] >= times.length || !Number.isFinite(values[point])) return null;
  }
  for (var time = 0; time < times.length; time++) {
    if (!Number.isFinite(times[time])) return null;
  }
  var timing = null;
  if (IS_SUPERWATCH_MODE && envelope.sampleTiming) {
    var supplied = envelope.sampleTiming;
    var columns = new Uint8Array(supplied.columns);
    var segments = new Uint32Array(supplied.segmentIds);
    if (!Number.isFinite(supplied.startMs) || !Number.isFinite(supplied.endMs) || supplied.endMs < supplied.startMs ||
        !Number.isFinite(supplied.thresholdMs) || supplied.thresholdMs <= 0 ||
        (supplied.maxIntervalMs !== null && (!Number.isFinite(supplied.maxIntervalMs) || supplied.maxIntervalMs < 0)) ||
        !Number.isSafeInteger(supplied.intervalCount) || supplied.intervalCount < 0 ||
        !Number.isSafeInteger(supplied.gapCount) || supplied.gapCount < 0 || supplied.gapCount > supplied.intervalCount ||
        columns.length !== envelope.pixelWidth || segments.length !== envelope.pointCount) return null;
    timing = { startMs: supplied.startMs, endMs: supplied.endMs, thresholdMs: supplied.thresholdMs,
      maxIntervalMs: supplied.maxIntervalMs, intervalCount: supplied.intervalCount, gapCount: supplied.gapCount,
      columns: columns, segmentIds: segments, emptyIntervals: supplied.emptyIntervals,
      channelIntervals: supplied.channelIntervals };
  }
  return { times: times, timeIndices: timeIndices, values: values, offsets: offsets, sampleTiming: timing };
}

function getBinaryEnvelopeChannelRange(name) {
  if (!IS_SUPERWATCH_MODE || !binaryEnvelope) return null;
  var channel = binaryChannelIndex[name];
  if (channel === undefined) return null;
  var start = binaryEnvelope.offsets[channel];
  var end = binaryEnvelope.offsets[channel + 1];
  if (end <= start) return null;
  var minimum = Infinity;
  var maximum = -Infinity;
  for (var point = start; point < end; point++) {
    var value = calculatedValue(name, binaryEnvelope.values[point]);
    if (value < minimum) minimum = value;
    if (value > maximum) maximum = value;
  }
  return Number.isFinite(minimum) && Number.isFinite(maximum)
    ? { min: minimum, max: maximum, count: end - start }
    : null;
}

// Bounds come from original neighbours, also when both fall outside the viewport.
function emptyIntervalMs(channel, targetMs) {
  var timing = binaryEnvelope.sampleTiming;
  var bounds = timing && (timing.channelIntervals ? timing.channelIntervals[channel] : timing.emptyIntervals);
  if (!bounds || !bounds.length) return 0;
  var lo = 0, hi = bounds.length / 2;
  while (lo < hi) {
    var mid = (lo + hi) >>> 1;
    if (bounds[mid * 2 + 1] <= targetMs) lo = mid + 1;
    else hi = mid;
  }
  return bounds[lo * 2] < targetMs && targetMs < bounds[lo * 2 + 1]
    ? bounds[lo * 2 + 1] - bounds[lo * 2] : 0;
}

function nearestBinaryEnvelopeSample(name, viewTime) {
  if (!IS_SUPERWATCH_MODE || !binaryEnvelope || binaryTimeOrigin === null) return null;
  var channel = binaryChannelIndex[name];
  if (channel === undefined) return null;
  var targetMs = (binaryTimeOrigin + viewTime) * 1000;
  if (emptyIntervalMs(channel, targetMs)) return null;
  var start = binaryEnvelope.offsets[channel];
  var end = binaryEnvelope.offsets[channel + 1];
  if (start === end) return null;
  var lo = start, hi = end;
  var times = binaryEnvelope.times, indices = binaryEnvelope.timeIndices;
  while (lo < hi) {
    var mid = (lo + hi) >>> 1;
    if (times[indices[mid]] < targetMs) lo = mid + 1;
    else hi = mid;
  }
  var point = lo;
  if (lo === end || (lo > start && targetMs - times[indices[lo - 1]] <= times[indices[lo]] - targetMs)) point--;
  return { value: binaryEnvelope.values[point], distance: Math.abs(times[indices[point]] - targetMs) / 1000 };
}

function renderBinaryEnvelope(envelope, renderWhilePaused) {
  if (replaySession && !envelope.replay) return false;
  if (!IS_BINARY_WAVEFORM_MODE) return false;
  if (singleTriggerCaptureFrozen) return true;
  canvas.dataset.binaryEnvelopeRequestId = String(envelope && envelope.requestId !== undefined
    ? envelope.requestId : '');
  canvas.dataset.binaryEnvelopeInteractive = renderWhilePaused ? 'true' : 'false';
  // Keep background updates from replacing the frozen pause/stop snapshot.
  // An explicit viewport request may still paint its historical range.
  if (IS_SUPERWATCH_MODE && paused && !renderWhilePaused) {
    canvas.dataset.binaryEnvelopeState = 'frozen';
    return true;
  }
  var parsed = parseBinaryEnvelope(envelope);
  if (!parsed) {
    canvas.dataset.binaryEnvelopeState = 'invalid';
    return false;
  }
  canvas.dataset.binaryEnvelopeState = 'rendered';
  // The worker can advance past the last UI summary before handling pause.
  // Use the retained snapshot's bounds, then request its actual visible range.
  if (IS_SUPERWATCH_MODE && paused && frozenFullTimeRange && binaryTimeOrigin !== null &&
      Number.isFinite(envelope.frozenStartMs) && Number.isFinite(envelope.frozenEndMs) &&
      envelope.frozenEndMs > envelope.frozenStartMs) {
    var actualMin = envelope.frozenStartMs / 1000 - binaryTimeOrigin;
    var actualMax = envelope.frozenEndMs / 1000 - binaryTimeOrigin;
    if (frozenFullTimeRange.tMin !== actualMin || frozenFullTimeRange.tMax !== actualMax) {
      frozenFullTimeRange = { tMin: actualMin, tMax: actualMax };
      if (binaryVisibleRangeRequester) binaryVisibleRangeRequester();
      return true;
    }
  }
  canvas.dataset.binaryEnvelopePoints = String(envelope.pointCount);
  binaryEnvelope = parsed;
  updateSampleTimingStatus();
  if (!paused || renderWhilePaused) {
    drawChart();
    drawMinimap();
    var now = performance.now();
    if (now - binaryLastUiPaint >= 200) {
      binaryLastUiPaint = now;
      updateUI();
      updateWatchTable();
    }
  }
  return true;
}

function resetBinaryStream() {
  if (replaySession) return;
  if (!IS_BINARY_WAVEFORM_MODE) return;
  superwatchWriteEvents = [];
  superwatchLastWriteEvent = 0;
  singleTriggerCaptureFrozen = false;
  binaryTimeOrigin = null;
  binaryLastTimestamp = null;
  binaryLastSequence = null;
  binaryLastDetailSequence = null;
  binaryEnvelope = null;
  binaryBufferStart = null;
  updateSampleTimingStatus();
  binaryBufferEnd = null;
  binaryBufferedSamples = 0;
  requestBinaryDetail(false);
  resetBinarySampleRate();
  clearFrozenView();
  for (var channel = 0; channel < binaryChannelNames.length; channel++) {
    var field = FIELDS[binaryChannelNames[channel]];
    if (field && field.ringBuf) field.ringBuf.clear();
  }
  // A new acquisition resets the Worker too. Re-enable full sample delivery
  // and discard trigger history from the previous time base, including Done.
  if (triggerSettings.enabled) armTrigger();
}

var lastBinaryHealth = null;
var acquisitionError = '';
function updateBinaryHealth(health) {
  if (!IS_BINARY_WAVEFORM_MODE || !health) return;
  lastBinaryHealth = health;
  renderBinaryHealth();
}

function renderBinaryHealth() {
  renderFailure();
  var health = lastBinaryHealth;
  if (!IS_BINARY_WAVEFORM_MODE || !health) return;
  var stateBadge = document.getElementById('transport-state-badge');
  var healthBadge = document.getElementById('transport-health-badge');
  var phase = String(health.phase || 'stopped');
  if (stateBadge) {
    var deviceOffline = CONFIG.deviceConnected === false;
    var failure = acquisitionError || health.error;
    var phaseName = CONFIG.lang === 'en' ? phase : ({
      connected: '已连接', connecting: '连接中', reconnecting: '重连中', error: '异常', stopped: '已停止'
    })[phase] || phase;
    stateBadge.textContent = failure ? (acquisitionError ? t('capture_error') : t('channel_error')) :
      t('view_channel') + ' ' + phaseName +
      (health.reconnectDelayMs ? ' (' + health.reconnectDelayMs + ' ms)' : '') +
      (deviceOffline ? ' · ' + t('device_disconnected') : '');
    stateBadge.className = 'badge ' + (
      failure ? 'badge-err' : deviceOffline ? 'badge-warn' :
      phase === 'connected' ? 'badge-ok' :
      phase === 'error' ? 'badge-err' :
      phase === 'stopped' ? 'badge-info' : 'badge-warn'
    );
    stateBadge.title = failure ? (controlError && CONFIG.displayError ? CONFIG.displayError(failure) : failureText) : t('view_channel_tip');
  }
  if (healthBadge) {
    var transportDroppedBatches = Math.max(0, Number(health.transportDroppedBatches) || 0);
    var backendDroppedBatches = Math.max(0, Number(health.backendDroppedBatches) || 0);
    var backendDroppedItems = Math.max(0, Number(health.backendDroppedItems) || 0);
    var bufferedSamples = Math.max(0, Number(health.bufferedSamples) || 0);
    var healthText = 'transport ' + transportDroppedBatches +
      ' / backend ' + backendDroppedBatches + '/' + backendDroppedItems +
      ' / buffer ' + bufferedSamples;
    healthBadge.textContent = healthText;
    healthBadge.title = healthText;
    healthBadge.className = 'badge ' + (
      transportDroppedBatches || backendDroppedBatches || backendDroppedItems
        ? 'badge-warn' : 'badge-info'
    );
  }
}

function renderBinaryFrame() {
  if (!IS_BINARY_WAVEFORM_MODE || paused) return;
  drawChart();
  drawMinimap();
  updateUI();
  updateWatchTable();
}

function updateReplayControls() {
  if (!replaySession) return;
  var playing = replaySession.playing;
  document.getElementById('btn-start').disabled = playing;
  var fastestButton = document.getElementById('btn-fastest');
  if (fastestButton) fastestButton.disabled = true;
  document.getElementById('btn-pause').disabled = false;
  document.getElementById('btn-pause').setAttribute('data-i18n', playing ? 'pause' : 'resume');
  document.getElementById('btn-pause').removeAttribute('title');
  document.getElementById('btn-pause').textContent = playing ? t('pause') : t('resume');
  document.getElementById('btn-stop').disabled = false;
  document.getElementById('btn-start').classList.toggle('active', playing);
  document.getElementById('btn-pause').classList.toggle('active', !playing);
  var badge = document.getElementById('collection-status-badge');
  badge.removeAttribute('data-i18n');
  badge.textContent = (CONFIG.lang === 'en' ? 'Replay · ' : '回放 · ') + t(playing ? 'running' : 'paused');
  badge.className = playing ? 'status-running' : 'status-paused';
}

function replayWorkspace(layout, live) {
  var main = {id: 'main', name: t('replay_main'), height: 240};
  var panes = [main], defaultId = main.id;
  var styles = Object.fromEntries(binaryChannelNames.map(function(name) {
    return [name, Object.assign({}, signalStyle(name), {pane: defaultId, group: defaultId})];
  }));
  if (layout) {
    panes = layout.groups.map(function(g, i) {
      return {id: 'recorded-' + i, name: g.name, height: g.height};
    });
    var defaultPane = panes[layout.defaultGroup];
    defaultId = defaultPane.id;
    binaryChannelNames.forEach(function(name) {
      var member = layout.members[name];
      var pane = member && panes[member[0]];
      styles[name].pane = styles[name].group = (pane || defaultPane).id;
      delete styles[name].order;
      if (member && Number.isInteger(member[1])) styles[name].order = member[1];
    });
  } else if (live && binaryChannelNames.some(function(name) { return Object.hasOwn(live.signals, name); })) {
    defaultId = live.defaultGroup || live.panes[0].id;
    var used = new Set([defaultId]);
    binaryChannelNames.forEach(function(name) {
      var pane = assignedPane(live, name);
      styles[name].pane = styles[name].group = pane;
      used.add(pane);
    });
    panes = live.panes.filter(function(p) { return used.has(p.id); }).map(function(p) { return Object.assign({}, p); });
  }
  return {version: 2, defaultGroup: defaultId, groups: panes, panes: panes, signals: styles};
}

function beginReplay(metadata, control) {
  if (!IS_SUPERWATCH_MODE) return false;
  if (replaySession) endReplay();
  var liveChannels = replayLiveChannels;
  var liveHidden = Object.keys(hiddenChannelNames);
  var liveSignals = signalSubset;
  var liveSignalsOverride = signalSubsetOverride;
  signalSubset = null;
  signalSubsetOverride = false;
  var liveSpan = superwatchTimelineSpan;
  var liveWorkspace = watchWorkspace, liveY = workspaceY;
  saveViewerPreferences();
  resetBinaryStream();
  setArraySnapshot(null);
  configureBinaryChannels(metadata.channels.map(function(channel) { return {name: channel.name, type: 'float'}; }));
  setHiddenChannels([]);
  replayLiveChannels = liveChannels;
  replaySession = {control: control, playing: false, duration: Math.max(.001, metadata.duration), liveHidden: liveHidden, liveSpan: liveSpan, liveSignals: liveSignals, liveSignalsOverride: liveSignalsOverride, liveWorkspace: liveWorkspace, liveY: liveY,
    overview: Object.fromEntries((metadata.overview || []).map(function(channel) { return [channel.name, channel.points.map(function(p, i) { return [p[0], p[1], channel.segments?.[i] || 0]; })]; }))};
  binaryTimeOrigin = 0;
  binaryBufferStart = 0;
  binaryBufferEnd = replaySession.duration;
  binaryBufferedSamples = metadata.rows;
  frozenFullTimeRange = {tMin: 0, tMax: replaySession.duration};
  frozenSharedYRange = null;
  collectionState = 'paused'; paused = true; renderPaused = true;
  superwatchTimelineSpan = Math.min(10, replaySession.duration);
  timelineView.offset = 0;
  document.getElementById('btn-apply-interval').disabled = true;
  document.getElementById('btn-apply-buffer').disabled = true;
  canvas.dataset.source = 'replay';
  workspaceSignature = null;
  applyWorkspace(replayWorkspace(metadata.layout, liveWorkspace));
  updateReplayControls();
  updateTimelineInteractionUI();
  drawChart(); drawMinimap();
  return true;
}

function setReplayPosition(position, playing, follow) {
  if (!replaySession) return;
  replaySession.playing = playing;
  if (follow) {
    var span = Math.min(replaySession.duration, superwatchTimelineSpan || replaySession.duration);
    var available = replaySession.duration - span;
    timelineView.offset = available > 0 ? Math.max(0, Math.min(1, (position - span) / available)) : 0;
  }
  canvas.dataset.replayPosition = String(position);
  updateReplayControls();
}

function renderReplayView(view) {
  if (!replaySession) return;
  var times = [], values = [], indices = [], offsets = [0], segments = [], columns = new Uint8Array(Math.max(1, view.width));
  view.channels.forEach(function(channel) {
    channel.points.forEach(function(point, index) {
      indices.push(times.length); times.push(point[0] * 1000); values.push(point[1]);
      segments.push(channel.segments ? channel.segments[index] : 0);
    });
    if (channel.columns) channel.columns.forEach(function(value, index) { columns[index] |= value; });
    offsets.push(values.length);
    var field = FIELDS[channel.name];
    if (field && field.ringBuf) {
      field.ringBuf.clear();
      if (Number.isFinite(channel.latest)) field.ringBuf.push(view.position, channel.latest);
    }
  });
  renderBinaryEnvelope({replay: true, requestId: view.id, mode: 'min-max-v1', timestampKind: 'sample-milliseconds',
    channelCount: view.channels.length, pointCount: values.length, pixelWidth: Math.max(1, view.width),
    times: new Float64Array(times).buffer, timeIndices: new Uint32Array(indices).buffer,
    values: new Float64Array(values).buffer, channelOffsets: new Uint32Array(offsets).buffer,
    sampleTiming: { thresholdMs: .020, maxIntervalMs: null, intervalCount: 0, gapCount: 0,
      channelIntervals: view.channels.map(function(c) { return (c.emptyIntervals || []).map(function(s) { return s * 1000; }); }),
      startMs: view.start * 1000, endMs: view.end * 1000, columns: columns.buffer, segmentIds: new Uint32Array(segments).buffer }}, true);
  updateUI(); updateWatchTable();
}

function endReplay() {
  if (!replaySession) return;
  var session = replaySession;
  replaySession = null;
  signalSubset = session.liveSignals;
  signalSubsetOverride = session.liveSignalsOverride;
  // Avoid saving offline channel preferences over the live layout.
  binaryChannelNames = []; binaryChannelSignature = null;
  configureBinaryChannels(replayLiveChannels);
  resetBinaryStream();
  setHiddenChannels(session.liveHidden);
  if (sharedWorkspaceSnapshot) setWorkspace(sharedWorkspaceSnapshot, true);
  else applyWorkspace(session.liveWorkspace);
  if (JSON.stringify(watchWorkspace) === JSON.stringify(session.liveWorkspace)) workspaceY = session.liveY;
  superwatchTimelineSpan = session.liveSpan;
  paused = false; renderPaused = false;
  document.getElementById('btn-apply-interval').disabled = false;
  document.getElementById('btn-apply-buffer').disabled = false;
  canvas.dataset.source = 'live';
  if (replayLiveStatus) syncDashboardStatus(replayLiveStatus);
  else updateCollectionUI('stopped');
  if (pendingProfilePreferences) {
    var pendingProfile = pendingProfilePreferences;
    pendingProfilePreferences = null;
    applyProfilePreferences(pendingProfile.saved, pendingProfile.path);
  }
  drawChart(); drawMinimap(); updateWatchTable();
}

function disposeViewer() {
  panelFrameIds.forEach(function(id) { window.cancelAnimationFrame(id); });
  panelFrameIds.clear();
  clearTimeout(autoTimeout);
  clearTimeout(triggerRearmTimer);
  saveViewerPreferences();
  clearTimeout(viewerPreferenceTimer);
  stopWatchColumnResize();
  viewerResizeObserver.disconnect();
  viewerAbortController.abort();
  // Edge can retain the last populated select. Detach it from the toolbar so
  // its siblings and their event handlers can be collected with the panel.
  root?.querySelector('#trigger-source')?.remove();
  if (es) es.close();
}

if (typeof window !== 'undefined') {
  if (!window.__waveformViewers) window.__waveformViewers = Object.create(null);
  var binaryViewer = window.__waveformViewers[viewerKey] || {};
  binaryViewer.mode = CONFIG.mode;
  binaryViewer.panelId = viewerKey;
  binaryViewer.setLanguage = function(lang) {
    CONFIG.lang = lang;
    if (translations) translations.setLang(lang);
    displayedFailure = null;
    renderBinaryHealth();
  };
  binaryViewer.getDisplayState = function() {
    return { ready: true, state: collectionState, paused: renderPaused, replay: !!replaySession,
      range: getBinaryVisibleRange(), channels: binaryChannelNames.slice(0, 64) };
  };
  binaryViewer.setDisplayPaused = function(paused) {
    if (replaySession || collectionState === 'stopped') throw new Error('Live SuperWatch display is not running');
    renderPaused = paused;
    updateCollectionUI(paused ? 'paused' : 'running');
  };
  binaryViewer.setWorkspace = setWorkspace;
  binaryViewer.getChannelColor = getChannelColor;
  binaryViewer.setProfilePreferences = applyProfilePreferences;
  binaryViewer.exportProfilePreferences = function() {
    if (!viewerPreferencesReady || replaySession) throw new Error('Finish replay and wait for live view preferences before saving');
    saveViewerPreferences(false);
    return JSON.parse(JSON.stringify(viewerPreferences));
  };
  binaryViewer.flushPreferences = function() { clearTimeout(viewerPreferenceTimer); saveViewerPreferences(true); };
  binaryViewer.getFormulas = function() { return binaryChannelNames.map(function(name) { return signalStyle(name).formula || ''; }); };
  binaryViewer.beginReplay = beginReplay;
  binaryViewer.recordingWorkspace = recordingWorkspace;
  binaryViewer.cacheExportContext = function() {
    var context = { originSeconds: binaryTimeOrigin || 0, workspace: recordingWorkspace() };
    if (!singleTriggerCaptureFrozen) return context;
    // Single-shot mode replaces the displayed history with per-channel trigger rings.
    var names = Object.keys(FIELDS).filter(function(name) {
      return !FIELDS[name].isArraySnapshot && FIELDS[name].ringBuf.count;
    });
    var stamps = new Set();
    names.forEach(function(name) {
      var ring = FIELDS[name].ringBuf;
      for (var i = 0; i < ring.count; i++) stamps.add(ring.timeAt(i));
    });
    var ordered = Array.from(stamps).sort(function(a, b) { return a - b; });
    var values = new Float32Array(ordered.length * names.length).fill(NaN);
    names.forEach(function(name, column) {
      var ring = FIELDS[name].ringBuf, i = 0;
      ordered.forEach(function(time, row) {
        if (i < ring.count && ring.timeAt(i) === time) values[row * names.length + column] = ring.valueAt(i++);
      });
    });
    context.originSeconds = 0;
    context.snapshot = { itemCount: ordered.length, names: names,
      times: Float64Array.from(ordered, function(time) { return time * 1000; }).buffer,
      values: values.buffer, boundaries: new Uint8Array(ordered.length).buffer };
    return context;
  };
  binaryViewer.replayGroups = replayGroups;
  binaryViewer.setReplayPosition = setReplayPosition;
  binaryViewer.renderReplayView = renderReplayView;
  binaryViewer.endReplay = endReplay;
  binaryViewer.isReplaying = function() { return !!replaySession; };
  binaryViewer.setReplayHiddenChannels = function(names) { if (replaySession) setHiddenChannels(names, true); };
  binaryViewer.configureBinaryChannels = configureBinaryChannels;
  binaryViewer.acceptBinaryBatch = acceptBinaryBatch;
  binaryViewer.acceptBinarySummary = acceptBinarySummary;
  binaryViewer.getBinaryVisibleRange = getBinaryVisibleRange;
  binaryViewer.renderBinaryEnvelope = renderBinaryEnvelope;
  binaryViewer.setBinaryHistoryRequester = setBinaryHistoryRequester;
  binaryViewer.setBinaryCapacityRequester = setBinaryCapacityRequester;
  binaryViewer.setBinaryDetailRequester = setBinaryDetailRequester;
  binaryViewer.setBinaryVisibleRangeRequester = setBinaryVisibleRangeRequester;
  binaryViewer.setBinaryFreezeRequester = setBinaryFreezeRequester;
  binaryViewer.getStorageDiagnostics = getBinaryStorageDiagnostics;
  binaryViewer.exportBinaryHistorySnapshot = exportBinaryHistorySnapshot;
  binaryViewer.resetBinaryStream = resetBinaryStream;
  binaryViewer.updateBinaryHealth = updateBinaryHealth;
  binaryViewer.updateAcquisitionStatus = syncDashboardStatus;
  binaryViewer.setHiddenChannels = setHiddenChannels;
  binaryViewer.setArraySnapshot = setArraySnapshot;
  binaryViewer.renderBinaryFrame = renderBinaryFrame;
  binaryViewer.setDeviceConnected = setDeviceConnected;
  binaryViewer.dispose = disposeViewer;
  binaryViewer.es = es;
  Object.defineProperty(window.__waveformViewers, viewerKey, { value: binaryViewer, writable: true, configurable: true, enumerable: true });
}

// ============================================================
// Get visible time range (with timeline zoom/offset)
// ============================================================
function computeFullTimeRange() {
  if (IS_SUPERWATCH_MODE && binaryTimeOrigin !== null &&
      Number.isFinite(binaryBufferStart) && Number.isFinite(binaryBufferEnd)) {
    var retainedMin = binaryBufferStart - binaryTimeOrigin;
    var retainedMax = binaryBufferEnd - binaryTimeOrigin;
    // Do not invent a one-second history when a high-rate buffer retains less.
    if (retainedMax <= retainedMin) retainedMin = retainedMax - 0.000001;
    return { tMin: retainedMin, tMax: retainedMax };
  }
  var tMax = 0, tMin = Infinity;
  for (var k in FIELDS) {
    var pts = FIELDS[k].ringBuf;
    if (FIELDS[k].isArraySnapshot) continue;
    if (pts.count === 0) continue;
    var oldest = pts.oldest();
    var latest = pts.latest();
    if (oldest && oldest.t < tMin) tMin = oldest.t;
    if (latest && latest.t > tMax) tMax = latest.t;
  }
  if (!Number.isFinite(tMin)) tMin = 0;
  if (IS_SUPERWATCH_MODE && Number.isFinite(currentInterval) && currentInterval > 0) {
    // Reserve only the live viewport during prefill. Retained history grows
    // independently behind it and becomes navigable after pause.
    var prefillSpan = Number.isFinite(superwatchTimelineSpan)
      ? superwatchTimelineSpan
      : Math.max(1, (INITIAL_RING_BUFFER_CAPACITY - 1) * currentInterval);
    if (tMax - tMin < prefillSpan) tMin = tMax - prefillSpan;
  }
  if (tMax - tMin < 1) tMin = tMax - 1;
  return { tMin: tMin, tMax: tMax };
}

function getFullTimeRange() {
  if (IS_SUPERWATCH_MODE && paused && frozenFullTimeRange) {
    return { tMin: frozenFullTimeRange.tMin, tMax: frozenFullTimeRange.tMax };
  }
  return computeFullTimeRange();
}

function getVisibleTimeRange() {
  var full = getFullTimeRange();
  var range = full.tMax - full.tMin;
  if (range <= 0) return full;

  var visibleRange;
  if (IS_SUPERWATCH_MODE && superwatchTimelineSpan !== null) {
    visibleRange = superwatchTimelineSpan === Infinity
      ? range
      : Math.min(range, superwatchTimelineSpan);
    timelineView.zoom = range / visibleRange;
  } else {
    visibleRange = range / timelineView.zoom;
  }
  if (IS_SUPERWATCH_MODE && collectionState === 'running') {
    var liveAvailable = Math.max(0, range - visibleRange);
    superwatchTimelineLag = Math.max(0, Math.min(liveAvailable, superwatchTimelineLag));
    timelineView.offset = liveAvailable > 0
      ? 1 - superwatchTimelineLag / liveAvailable
      : 1;
  }
  var offset = timelineView.offset * (range - visibleRange);
  return {
    tMin: full.tMin + offset,
    tMax: full.tMin + offset + visibleRange
  };
}

// ============================================================
// Per-channel Y-axis (Task 5I)
// ============================================================
function getChannelYRange(name) {
  var m = FIELDS[name];
  var envelopeRange = getBinaryEnvelopeChannelRange(name);
  if (!m || (m.isArraySnapshot ? !m.arrayValues || m.arrayValues.length < 1 :
      (!envelopeRange && m.ringBuf.count < 1))) return null;
  var ys = ensureChannelYState(name);

  var baseMin = m.isArraySnapshot ? Math.min.apply(null, m.arrayValues) :
    (envelopeRange ? envelopeRange.min : m.ringBuf._min);
  var baseMax = m.isArraySnapshot ? Math.max.apply(null, m.arrayValues) :
    (envelopeRange ? envelopeRange.max : m.ringBuf._max);
  if (signalStyle(name).formula) { var converted = calculatedRange(name); baseMin = converted.min; baseMax = converted.max; }
  if (!Number.isFinite(baseMin)) baseMin = 0;
  if (!Number.isFinite(baseMax)) baseMax = 1;
  var pad = (baseMax - baseMin) * 0.1 || 1;
  baseMin -= pad; baseMax += pad;

  if (
    ys.autoRange === false &&
    Number.isFinite(Number(ys.manualMin)) &&
    Number.isFinite(Number(ys.manualMax)) &&
    Number(ys.manualMax) > Number(ys.manualMin)
  ) {
    return { yMin: Number(ys.manualMin), yMax: Number(ys.manualMax) };
  }
  if (ys.zoom === 1) return { yMin: baseMin, yMax: baseMax };

  var range = baseMax - baseMin;
  var center = (baseMin + baseMax) / 2 + ys.offset;
  var zoomedRange = range / ys.zoom;
  return {
    yMin: center - zoomedRange / 2,
    yMax: center + zoomedRange / 2
  };
}

function getAutoSharedYRange(excludedName) {
  var yMin = Infinity;
  var yMax = -Infinity;
  for (var name in FIELDS) {
    var field = FIELDS[name];
    if (excludedName && name === excludedName) continue;
    if (!field.visible) continue;
    if (signalStyle(name).formula) {
      var converted = calculatedRange(name);
      if (Number.isFinite(converted.min)) yMin = Math.min(yMin, converted.min);
      if (Number.isFinite(converted.max)) yMax = Math.max(yMax, converted.max);
      continue;
    }
    if (field.isArraySnapshot) {
      if (!field.arrayValues || !field.arrayValues.length) continue;
      yMin = Math.min(yMin, Math.min.apply(null, field.arrayValues));
      yMax = Math.max(yMax, Math.max.apply(null, field.arrayValues));
    } else {
      var envelopeRange = getBinaryEnvelopeChannelRange(name);
      if (envelopeRange) {
        yMin = Math.min(yMin, envelopeRange.min);
        yMax = Math.max(yMax, envelopeRange.max);
      } else {
        if (!field.ringBuf || field.ringBuf.count < 1) continue;
        if (Number.isFinite(field.ringBuf._min)) yMin = Math.min(yMin, field.ringBuf._min);
        if (Number.isFinite(field.ringBuf._max)) yMax = Math.max(yMax, field.ringBuf._max);
      }
    }
  }
  if (!Number.isFinite(yMin) || !Number.isFinite(yMax)) return null;
  var pad = (yMax - yMin) * 0.1 || 1;
  yMin -= pad;
  yMax += pad;
  return { yMin: yMin, yMax: yMax };
}

function hasManualSharedYRange() {
  return globalYView.autoRange === false &&
    globalYView.manualMin !== null && globalYView.manualMin !== undefined && globalYView.manualMin !== '' &&
    globalYView.manualMax !== null && globalYView.manualMax !== undefined && globalYView.manualMax !== '' &&
    Number.isFinite(Number(globalYView.manualMin)) &&
    Number.isFinite(Number(globalYView.manualMax)) &&
    Number(globalYView.manualMax) > Number(globalYView.manualMin);
}

function getSharedYRange(excludedName) {
  if (hasManualSharedYRange()) {
    return {
      yMin: Number(globalYView.manualMin),
      yMax: Number(globalYView.manualMax)
    };
  }
  if (IS_SUPERWATCH_MODE && paused && frozenSharedYRange && !excludedName) {
    return { yMin: frozenSharedYRange.yMin, yMax: frozenSharedYRange.yMax };
  }
  var autoRange = getAutoSharedYRange(excludedName);
  if (!autoRange) return null;
  var yMin = autoRange.yMin;
  var yMax = autoRange.yMax;
  var range = yMax - yMin;
  var center = (yMin + yMax) / 2 + globalYView.offset;
  var visibleRange = range / globalYView.zoom;
  return {
    yMin: center - visibleRange / 2,
    yMax: center + visibleRange / 2
  };
}

function getSuperwatchPanelAtY(localY) {
  if (chartPanelLayout && chartPanelLayout.panes) {
    return chartPanelLayout.panes.find(function(p) { return localY >= p.top && localY <= p.top+p.height+12; }) || chartPanelLayout.panes[0];
  }
  if (!IS_SUPERWATCH_MODE || !chartPanelLayout || !chartPanelLayout.split) {
    return { kind: 'main', top: chartPanelLayout ? chartPanelLayout.mainTop : 0, height: chartPanelLayout ? chartPanelLayout.mainHeight : 1 };
  }
  if (localY >= chartPanelLayout.splitTop && localY <= chartPanelLayout.splitTop + chartPanelLayout.splitHeight) {
    return { kind: 'split', name: splitChannelName, top: chartPanelLayout.splitTop, height: chartPanelLayout.splitHeight };
  }
  return { kind: 'main', top: chartPanelLayout.mainTop, height: chartPanelLayout.mainHeight };
}

function getPanelYRange(panel) {
  if (panel && panel.kind === "workspace") return workspaceRange(panel);
  if (panel && panel.kind === 'split' && panel.name) return getChannelYRange(panel.name);
  return getSharedYRange(splitChannelName);
}

function setPanelYRange(panel, yMin, yMax) {
  if (panel && panel.kind === 'workspace') {
    if (!Number.isFinite(yMin) || !Number.isFinite(yMax) || yMax <= yMin) return false;
    workspaceY[panel.id] = {yMin:yMin,yMax:yMax}; return true;
  }
  if (panel && panel.kind === 'split' && panel.name) {
    var ys = ensureChannelYState(panel.name);
    yMin = Number(yMin);
    yMax = Number(yMax);
    if (!Number.isFinite(yMin) || !Number.isFinite(yMax) || !(yMax > yMin)) return false;
    ys.autoRange = false;
    ys.zoom = 1;
    ys.offset = 0;
    ys.manualMin = yMin;
    ys.manualMax = yMax;
    return true;
  }
  return setManualSharedYRange(yMin, yMax);
}

function zoomPanelYAt(panel, anchorRatio, deltaY) {
  var current = getPanelYRange(panel);
  if (!current) return false;
  var ratio = Number(anchorRatio);
  if (!Number.isFinite(ratio)) ratio = 0.5;
  ratio = Math.max(0, Math.min(1, ratio));
  var span = current.yMax - current.yMin;
  if (!(span > 0)) return false;
  var anchor = current.yMax - ratio * span;
  var nextSpan = span * (deltaY > 0 ? 1.25 : 0.8);
  return setPanelYRange(
    panel,
    anchor - (1 - ratio) * nextSpan,
    anchor + ratio * nextSpan
  );
}

function resetPanelY(panel) {
  if (panel && panel.kind === 'workspace') { delete workspaceY[panel.id]; drawChart(); return; }
  if (panel && panel.kind === 'split' && panel.name) resetChannelY(panel.name);
  else globalYView = { zoom: 1, offset: 0, autoRange: true, manualMin: null, manualMax: null };
  drawChart();
}

function setManualSharedYRange(yMin, yMax) {
  if (yMin === null || yMin === undefined || yMin === '' ||
      yMax === null || yMax === undefined || yMax === '') return false;
  yMin = Number(yMin);
  yMax = Number(yMax);
  if (!Number.isFinite(yMin) || !Number.isFinite(yMax) || !(yMax > yMin)) return false;
  globalYView.autoRange = false;
  globalYView.manualMin = yMin;
  globalYView.manualMax = yMax;
  globalYView.zoom = 1;
  globalYView.offset = 0;
  return true;
}

function zoomSharedYAt(anchorRatio, deltaY) {
  var current = getSharedYRange();
  if (!current) return false;
  var ratio = Number(anchorRatio);
  if (!Number.isFinite(ratio)) ratio = 0.5;
  ratio = Math.max(0, Math.min(1, ratio));
  var span = current.yMax - current.yMin;
  if (!(span > 0)) return false;
  var anchor = current.yMax - ratio * span;
  var nextSpan = span * (deltaY > 0 ? 1.25 : 0.8);
  return setManualSharedYRange(
    anchor - (1 - ratio) * nextSpan,
    anchor + ratio * nextSpan
  );
}

function resetChannelY(name) {
  channelYState[name] = { zoom: 1, offset: 0, autoRange: true, manualMin: null, manualMax: null };
}

function clampAxisOffset(value) {
  if (!Number.isFinite(value)) return 0;
  return Math.max(0, Math.min(1, value));
}

// Live viewers may join at different times. Link span and lag from the
// newest sample, never their local epochs, buffers, replay or acquisition.
function linkedWorkbench() {
  if (!IS_SUPERWATCH_MODE || replaySession || renderPaused || collectionState !== 'running') return null;
  return root && root.closest && root.closest('.workbench[data-link-time="true"]');
}
function publishLiveViewport() {
  var group = linkedWorkbench();
  if (!group) return;
  window.dispatchEvent(new CustomEvent('mklink:live-viewport', {detail: {
    group: group, from: root, span: superwatchTimelineSpan, lag: superwatchTimelineLag
  }}));
}
addViewerGlobalListener(window, 'mklink:live-viewport', function(event) {
  var group = linkedWorkbench(), value = event.detail;
  if (!group || !value || value.group !== group || value.from === root) return;
  if (!(value.span === null || value.span === Infinity || (Number.isFinite(value.span) && value.span > 0))
      || !Number.isFinite(value.lag) || value.lag < 0) return;
  superwatchTimelineSpan = value.span;
  superwatchTimelineLag = value.lag;
  superwatchTimelineUserAdjusted = true;
  drawChart();
  drawMinimap();
});

function captureSuperwatchTimelineLag() {
  if (!IS_SUPERWATCH_MODE || collectionState !== 'running') return;
  var full = getFullTimeRange();
  var fullRange = full.tMax - full.tMin;
  if (!(fullRange > 0)) return;
  var visibleRange = superwatchTimelineSpan !== null
    ? (superwatchTimelineSpan === Infinity ? fullRange : Math.min(fullRange, superwatchTimelineSpan))
    : fullRange / timelineView.zoom;
  var available = Math.max(0, fullRange - visibleRange);
  superwatchTimelineLag = (1 - clampAxisOffset(timelineView.offset)) * available;
  publishLiveViewport();
}

function zoomTimelineAt(clientX, deltaY) {
  var full = getFullTimeRange();
  var fullRange = full.tMax - full.tMin;
  if (!(fullRange > 0)) return;
  if (IS_SUPERWATCH_MODE) superwatchTimelineUserAdjusted = true;
  var current = getVisibleTimeRange();
  var rect = canvas.getBoundingClientRect();
  var pointerX = Number.isFinite(clientX) ? clientX : rect.left + rect.width / 2;
  var left = IS_SUPERWATCH_MODE && chartPanelLayout ? chartPanelLayout.left : 0;
  var width = IS_SUPERWATCH_MODE && chartPanelLayout ? chartPanelLayout.width : rect.width;
  var ratio = clampAxisOffset((pointerX - rect.left - left) / Math.max(1, width));
  var anchor = current.tMin + ratio * (current.tMax - current.tMin);
  var factor = deltaY > 0 ? 0.8 : 1.25;
  var nextZoom = Math.max(1, Math.min(MAX_TIMELINE_ZOOM, timelineView.zoom * factor));
  timelineView.zoom = nextZoom;
  if (nextZoom === 1) {
    timelineView.offset = 0;
    if (IS_SUPERWATCH_MODE) superwatchTimelineSpan = Infinity;
  } else {
    var nextRange = fullRange / nextZoom;
    if (IS_SUPERWATCH_MODE) superwatchTimelineSpan = nextRange;
    var available = fullRange - nextRange;
    timelineView.offset = clampAxisOffset((anchor - ratio * nextRange - full.tMin) / available);
  }
  captureSuperwatchTimelineLag();
  drawChart();
  drawMinimap();
  requestBinaryVisibleRangeAfterTimelineChange();
}

function zoomVisibleY(deltaY, anchorRatio, panel) {
  var factor = deltaY > 0 ? 0.8 : 1.25;
  if (IS_SUPERWATCH_MODE) {
    zoomPanelYAt(panel || { kind: 'main' }, anchorRatio, deltaY);
    drawChart();
    return;
  }
  for (var name in FIELDS) {
    if (!FIELDS[name].visible || FIELDS[name].ringBuf.count < 2) continue;
    var state = ensureChannelYState(name);
    state.autoRange = false;
    state.manualMin = null;
    state.manualMax = null;
    state.zoom = Math.max(0.1, Math.min(100, state.zoom * factor));
  }
  drawChart();
}

function resetVisibleY() {
  globalYView = { zoom: 1, offset: 0, autoRange: true, manualMin: null, manualMax: null };
  for (var name in channelYState) resetChannelY(name);
  drawChart();
}

var axisDrag = null;

if (xAxisHit && yAxisHit) {
  xAxisHit.addEventListener('wheel', function(e) {
    e.preventDefault();
    zoomTimelineAt(e.clientX, e.deltaY);
  }, { passive: false, signal: viewerAbortController.signal });
  yAxisHit.addEventListener('wheel', function(e) {
    e.preventDefault();
    var rect = yAxisHit.getBoundingClientRect();
    var canvasRect = canvas.getBoundingClientRect();
    var panel = IS_SUPERWATCH_MODE
      ? getSuperwatchPanelAtY(e.clientY - canvasRect.top)
      : null;
    var ratio = panel
      ? (e.clientY - canvasRect.top - panel.top) / Math.max(1, panel.height)
      : (e.clientY - rect.top) / Math.max(1, rect.height);
    zoomVisibleY(e.deltaY, ratio, panel);
  }, { passive: false, signal: viewerAbortController.signal });

  xAxisHit.addEventListener('mousedown', function(e) {
    if (e.button !== 0 || timelineView.zoom <= 1) return;
    axisDrag = { mode: 'x', startX: e.clientX, startOffset: timelineView.offset };
    e.preventDefault();
  }, { signal: viewerAbortController.signal });
  yAxisHit.addEventListener('mousedown', function(e) {
    if (e.button !== 0) return;
    if (IS_SUPERWATCH_MODE) {
      var yRect = canvas.getBoundingClientRect();
      var panel = getSuperwatchPanelAtY(e.clientY - yRect.top);
      var panelRange = getPanelYRange(panel);
      if (!panelRange) return;
      axisDrag = {
        mode: 'y-panel',
        panel: panel,
        startY: e.clientY,
        yMin: panelRange.yMin,
        yMax: panelRange.yMax,
        range: panelRange.yMax - panelRange.yMin,
        height: Math.max(1, panel.height)
      };
      e.preventDefault();
      return;
    }
    var offsets = {};
    var ranges = {};
    for (var name in FIELDS) {
      if (!FIELDS[name].visible ||
          (FIELDS[name].isArraySnapshot ? !FIELDS[name].arrayValues || FIELDS[name].arrayValues.length < 2 : FIELDS[name].ringBuf.count < 2)) continue;
      var state = ensureChannelYState(name);
      var range = getChannelYRange(name);
      state.autoRange = false;
      state.manualMin = null;
      state.manualMax = null;
      offsets[name] = state.offset;
      ranges[name] = range ? range.yMax - range.yMin : 1;
    }
    axisDrag = { mode: 'y', startY: e.clientY, offsets: offsets, ranges: ranges };
    e.preventDefault();
  }, { signal: viewerAbortController.signal });

  addViewerGlobalListener(window, 'mousemove', function(e) {
    if (!axisDrag) return;
    var rect = canvas.getBoundingClientRect();
    if (axisDrag.mode === 'plot-panel') {
      var plotPixelDx = e.clientX - axisDrag.startX;
      var plotPixelDy = e.clientY - axisDrag.startY;
      if (!axisDrag.panX && axisDrag.panTimeline && Math.abs(plotPixelDx) >= 5) axisDrag.panX = true;
      if (!axisDrag.panY && Math.abs(plotPixelDy) >= 5) axisDrag.panY = true;
      if (!axisDrag.panX && !axisDrag.panY) return;
      if (!axisDrag.moved) {
        axisDrag.moved = true;
        probeDownPos = null;
      }
      if (axisDrag.panY) {
        var plotShift = plotPixelDy / axisDrag.plotHeight * axisDrag.range;
        setPanelYRange(axisDrag.panel, axisDrag.yMin + plotShift, axisDrag.yMax + plotShift);
      }
      if (axisDrag.panX) {
        var plotDx = plotPixelDx / axisDrag.plotWidth;
        timelineView.offset = clampAxisOffset(
          axisDrag.startTimelineOffset - plotDx * axisDrag.timelinePanScale
        );
        captureSuperwatchTimelineLag();
        drawMinimap();
        requestBinaryVisibleRangeAfterTimelineChange();
      }
      drawChart();
    } else if (axisDrag.mode === 'x') {
      var dx = (e.clientX - axisDrag.startX) / Math.max(1, rect.width);
      timelineView.offset = clampAxisOffset(axisDrag.startOffset - dx);
      captureSuperwatchTimelineLag();
      drawChart();
      drawMinimap();
      requestBinaryVisibleRangeAfterTimelineChange();
    } else if (axisDrag.mode === 'y-panel') {
      var sharedDy = (e.clientY - axisDrag.startY) / axisDrag.height;
      var sharedShift = sharedDy * axisDrag.range;
      setPanelYRange(axisDrag.panel, axisDrag.yMin + sharedShift, axisDrag.yMax + sharedShift);
      drawChart();
    } else {
      var dy = (e.clientY - axisDrag.startY) / Math.max(1, rect.height);
      for (var name in axisDrag.offsets) {
        ensureChannelYState(name).offset = axisDrag.offsets[name] + dy * axisDrag.ranges[name];
      }
      drawChart();
    }
  });
  addViewerGlobalListener(window, 'mouseup', function() { axisDrag = null; });

  xAxisHit.addEventListener('dblclick', function() {
    resetTimelineView();
    publishLiveViewport();
    drawChart();
    drawMinimap();
    requestBinaryVisibleRangeAfterTimelineChange();
  }, { signal: viewerAbortController.signal });
  yAxisHit.addEventListener('dblclick', function(e) {
    if (!IS_SUPERWATCH_MODE) {
      resetVisibleY();
      return;
    }
    var canvasRect = canvas.getBoundingClientRect();
    resetPanelY(getSuperwatchPanelAtY(e.clientY - canvasRect.top));
  }, { signal: viewerAbortController.signal });
}

function getArrayOnlySnapshot() {
  var snapshot = null;
  for (var name in FIELDS) {
    var field = FIELDS[name];
    if (!field.visible) continue;
    if (field.isArraySnapshot && field.arrayValues && field.arrayValues.length) snapshot = field;
    else if (field.ringBuf.count || binaryChannelIndex[name] !== undefined) return null;
  }
  return snapshot;
}

function formatTimeAxisValue(seconds) {
  if (timeUnit === 'us') return Math.round(seconds * 1000000) + 'us';
  if (timeUnit === 's') return seconds.toFixed(3) + 's';
  return (seconds * 1000).toFixed(1) + 'ms';
}

// Keep the graticule fixed to the plot while the time under each division changes.
function timeGrid(min, max, width) {
  // Subtracting panned timestamps can move a half-pixel tick across a rounding tie.
  var span = Number((max - min).toPrecision(12));
  if (!isFinite(span) || span <= 0) return null;
  var raw = span / Math.max(2, Math.min(10, Math.floor(width / 100))) * (1 - 1e-12);
  var magnitude = Math.pow(10, Math.floor(Math.log10(raw)));
  var fraction = raw / magnitude;
  var step = (fraction <= 1 ? 1 : fraction <= 2 ? 2 : fraction <= 5 ? 5 : 10) * magnitude;
  var scale = step < 0.001 ? 1000000 : step < 1 ? 1000 : 1;
  var unit = scale === 1000000 ? 'μs' : scale === 1000 ? 'ms' : 's';
  var decimals = Math.max(0, Math.min(8, 2 - Math.floor(Math.log10(step * scale) + 1e-9)));
  function label(value) {
    return String(Number((value * scale).toFixed(decimals)));
  }
  var ticks = [], minor = step / 5;
  for (var index = 0; index * minor <= span + minor * 1e-8 && index < 100; index++) {
    ticks.push({ time: min + index * minor, fraction: index * minor / span, major: index % 5 === 0 });
  }
  return { step: step, unit: unit, label: label, division: label(step) + ' ' + unit + '/div', ticks: ticks };
}

function formatYAxisValue(value, span) {
  var absValue = Math.abs(value);
  var absSpan = Math.abs(span);
  if (
    absValue >= 1000000 || (absValue > 0 && absValue < 0.0001) ||
    absSpan >= 10000000 || (absSpan > 0 && absSpan < 0.001)
  ) {
    return value.toExponential(2);
  }
  var step = absSpan / 5;
  var decimals = step >= 100 ? 0 : (step >= 10 ? 1 : (step >= 1 ? 2 : (step >= 0.1 ? 3 : 4)));
  var text = value.toFixed(decimals);
  if (decimals > 0) text = text.replace(/\.?0+$/, '');
  return text === '-0' ? '0' : text;
}

// ============================================================
// Canvas chart drawing (enhanced with per-channel Y, timeline, cursors)
// ============================================================
function drawChart() {
  var activePanes=activeWorkspacePanes();
  var workspaceWrap=document.getElementById('chart-wrap');
  if (activePanes && workspaceWrap) {
    // A single live plot must fit a compact grid cell, including the time axis.
    var desiredHeight = Math.max(142, activePanes.length * 130) + 'px';
    if (workspaceWrap.style.minHeight!==desiredHeight) workspaceWrap.style.minHeight=desiredHeight;
  }
  if (!resize()) return;
  resizeMinimap();
  var W = canvas.clientWidth || parseFloat(canvas.style.width);
  var H = canvas.clientHeight || parseFloat(canvas.style.height);
  if (!Number.isFinite(W) || !Number.isFinite(H) || W <= 0 || H <= 0) return;
  ctx.clearRect(0, 0, W, H);
  ctx.fillStyle = CHART_BG;
  ctx.fillRect(0, 0, W, H);

  // Get visible time range (with zoom/offset)
  var tr = getVisibleTimeRange();
  var tMin = tr.tMin, tMax = tr.tMax;
  var arrayOnly = getArrayOnlySnapshot();

  // The accepted envelope is the frozen snapshot while paused/stopped. Keep
  // drawing it during timeline interaction; background responses are filtered
  // by renderBinaryEnvelope and cannot replace it.
  var useBinaryEnvelope = IS_BINARY_WAVEFORM_MODE && binaryEnvelope;

  // Count visible channels
  var visChNames = sortedFieldNames().filter(function(k) {
    if (!FIELDS[k].visible) return false;
    if (FIELDS[k].isArraySnapshot) return !!FIELDS[k].arrayValues && FIELDS[k].arrayValues.length >= 2;
    var envelopeIndex = binaryChannelIndex[k];
    if (useBinaryEnvelope && envelopeIndex !== undefined) {
      return binaryEnvelope.offsets[envelopeIndex + 1] - binaryEnvelope.offsets[envelopeIndex] >= 2;
    }
    return FIELDS[k].ringBuf.count >= 1;
  });
  var mr = 16, mt = 8, mb = 32, ml = IS_SUPERWATCH_MODE ? 64 : 16;
  var pw = W - ml - mr;
  var ph = H - mt - mb;
  if (pw <= 0 || ph <= 0) return;

  var splitActive = !watchWorkspace && IS_SUPERWATCH_MODE && splitChannelName &&
    FIELDS[splitChannelName] && FIELDS[splitChannelName].visible &&
    visChNames.length >= 2;
  if (IS_SUPERWATCH_MODE && splitChannelName && !splitActive) {
    splitChannelName = null;
    updateChartLegend();
  }
  var panelGap = splitActive ? 12 : 0;
  var mainHeight = splitActive ? Math.max(1, Math.floor((ph - panelGap) / 2)) : ph;
  var splitHeight = splitActive ? Math.max(1, ph - panelGap - mainHeight) : 0;
  var mainTop = mt;
  var splitTop = splitActive ? mainTop + mainHeight + panelGap : 0;
  chartPanelLayout = {
    split: !!splitActive,
    mainTop: mainTop,
    mainHeight: mainHeight,
    splitTop: splitTop,
    splitHeight: splitHeight,
    left: ml,
    width: pw
  };
  updateSplitPanelControl(splitActive, splitActive ? mainTop + mainHeight + panelGap / 2 : null);
  var workspacePanels = null;
  if (IS_SUPERWATCH_MODE && watchWorkspace) {
    var totalWeight=activePanes.reduce(function(sum,p){return sum+p.height;},0);
    var availableHeight=Math.max(1,ph-(activePanes.length-1)*24);
    var top=mt;
    workspacePanels=activePanes.map(function(p){
      var height=availableHeight*p.height/totalWeight;
      var panel={kind:'workspace',id:p.id,name:p.name,top:top,height:height};
      top+=height+24; return panel;
    });
    chartPanelLayout.panes=workspacePanels;
    workspacePanels.forEach(function(p){p.range=workspaceRange(p);});
    syncWorkspaceDividers(workspacePanels);
    mainTop=workspacePanels[0].top; mainHeight=workspacePanels[0].height;
  }


  // Global Y range (shared in SuperWatch main panel, legacy per-channel in VOFA)
  var yMin = Infinity, yMax = -Infinity;
  var hasData = false;
  var mainYRange = null;
  var splitYRange = null;
  if (IS_SUPERWATCH_MODE) {
    mainYRange = workspacePanels ? workspacePanels[0].range : getSharedYRange(splitActive ? splitChannelName : null);
    if (!mainYRange) return;
    yMin = mainYRange.yMin;
    yMax = mainYRange.yMax;
    if (splitActive) {
      splitYRange = getChannelYRange(splitChannelName);
      if (!splitYRange) return;
    }
  } else {
    for (var k in FIELDS) {
      if (!FIELDS[k].visible) continue;
      var pts = FIELDS[k].ringBuf;
      if (pts.count < 2) continue;
      hasData = true;
      if (Number.isFinite(pts._min)) yMin = Math.min(yMin, pts._min);
      if (Number.isFinite(pts._max)) yMax = Math.max(yMax, pts._max);
    }
    if (!hasData) return;
    var pad = (yMax - yMin) * 0.1 || 1;
    yMin -= pad; yMax += pad;
    if (globalYView.zoom !== 1) {
      var yCenter = (yMin + yMax) / 2 + globalYView.offset;
      var yRange = (yMax - yMin) / globalYView.zoom;
      yMin = yCenter - yRange / 2;
      yMax = yCenter + yRange / 2;
    }
  }

  function tx(v) { return ml + (v - tMin) / (tMax - tMin || 1) * pw; }
  function tyGlobal(v) { return mainTop + mainHeight - (v - yMin) / (yMax - yMin || 1) * mainHeight; }

  // Per-channel Y: each channel normalized to its own min/max by default
  // (avoids small signals being crushed when channels have very different ranges)
  function tyForChannel(v, name) {
    v = calculatedValue(name, v);
    if (workspacePanels) {
      var panel=panelForSignal(name), range=panel.range;
      return panel.top+panel.height-(v-range.yMin)/(range.yMax-range.yMin || 1)*panel.height;
    }
    if (IS_SUPERWATCH_MODE) {
      if (splitActive && name === splitChannelName && splitYRange) {
        return splitTop + splitHeight - (v - splitYRange.yMin) /
          (splitYRange.yMax - splitYRange.yMin || 1) * splitHeight;
      }
      return tyGlobal(v);
    }
    if (!name) return tyGlobal(v);
    var yr = getChannelYRange(name);
    if (!yr) return tyGlobal(v);
    return mt + ph - (v - yr.yMin) / (yr.yMax - yr.yMin || 1) * ph;
  }

  // Grid — horizontal lines and Y labels are independent per SuperWatch panel.
  ctx.strokeStyle = GRID_COLOR;
  ctx.lineWidth = 0.5;
  var bodyStyle = getComputedStyle(document.body);
  var monoFont = bodyStyle.getPropertyValue('--font-mono');
  function drawPanelGrid(panelTop, panelHeight, panelRange) {
    for (var panelTick = 0; panelTick <= 5; panelTick++) {
      var panelY = Math.round(panelTop + panelHeight * panelTick / 5) + 0.5;
      ctx.beginPath();
      ctx.moveTo(ml, panelY); ctx.lineTo(ml + pw, panelY);
      ctx.stroke();
      if (IS_SUPERWATCH_MODE && panelRange) {
        var panelValue = panelRange.yMax - (panelRange.yMax - panelRange.yMin) * panelTick / 5;
        ctx.fillStyle = TEXT_DIM;
        ctx.font = '11px ' + monoFont;
        ctx.textAlign = 'right';
        ctx.fillText(formatYAxisValue(panelValue, panelRange.yMax - panelRange.yMin), ml - 8, panelY + 4);
      }
    }
  }
  if (workspacePanels) workspacePanels.forEach(function(panel) {
    drawPanelGrid(panel.top,panel.height,panel.range);
    ctx.fillStyle=TEXT_DIM; ctx.textAlign='left';ctx.font='bold 11px sans-serif';
    if (CONFIG.workbenchCapture && workspacePanels.length === 1 && panel.id === 'main' && panel.name === '默认分组') return;
    ctx.fillText(panel.name,ml+8,panel.top+12);
  });
  else drawPanelGrid(mainTop, mainHeight, IS_SUPERWATCH_MODE ? mainYRange : { yMin: yMin, yMax: yMax });
  if (splitActive) drawPanelGrid(splitTop, splitHeight, splitYRange);

  // Shared time divisions across all panels; minor ticks stay visually secondary.
  var timingGrid = IS_SUPERWATCH_MODE && !arrayOnly ? timeGrid(tMin, tMax, pw) : null;
  var timeTicks = timingGrid ? timingGrid.ticks : [0,1,2,3,4,5].map(function(i) {
    return {time:tMin+(tMax-tMin)*i/5,major:true,index:i};
  });
  for (var i = 0; i < timeTicks.length; i++) {
    var tick = timeTicks[i], xv = tick.time;
    var xp = Math.round(timingGrid ? ml + tick.fraction * pw : tx(xv)) + 0.5;
    ctx.globalAlpha = tick.major ? 1 : 0.35;
    ctx.lineWidth = tick.major ? 0.8 : 0.5;
    ctx.beginPath();
    if (workspacePanels) workspacePanels.forEach(function(panel){ctx.moveTo(xp,panel.top);ctx.lineTo(xp,panel.top+panel.height);});
    else {ctx.moveTo(xp, mainTop);ctx.lineTo(xp, mainTop+mainHeight);}
    if (splitActive) {ctx.moveTo(xp,splitTop);ctx.lineTo(xp,splitTop+splitHeight);}
    ctx.stroke();
    ctx.globalAlpha = 1;
    if (!tick.major) continue;
    ctx.fillStyle = TEXT_DIM;
    ctx.font = '11px ' + monoFont;
    ctx.textAlign = xp < ml+35 ? 'left' : xp > ml+pw-35 ? 'right' : 'center';
    ctx.fillText(arrayOnly
      ? String(arrayOnly.arrayStartIndex + Math.round((arrayOnly.arrayValues.length-1)*tick.index/5))
      : timingGrid ? timingGrid.label(xv)+' '+timingGrid.unit : formatTimeAxisValue(xv),xp,mt+ph+16);
  }
  ctx.fillStyle = TEXT_DIM;
  ctx.font = '11px ' + bodyStyle.getPropertyValue('--font-body');
  ctx.textAlign = 'center';
  ctx.fillText(arrayOnly ? 'index' : timingGrid ? 'time ('+timingGrid.unit+') · '+timingGrid.division : 'time ('+timeUnit+')',ml+pw/2,H-4);

  ctx.save();
  ctx.translate(10, mainTop + mainHeight/2);
  ctx.rotate(-Math.PI/2);
  ctx.fillText('value', 0, 0);
  ctx.restore();
  if (splitActive) {
    ctx.save();
    ctx.translate(10, splitTop + splitHeight/2);
    ctx.rotate(-Math.PI/2);
    ctx.fillText('value', 0, 0);
    ctx.restore();
    ctx.fillStyle = GRID_COLOR;
    ctx.fillRect(ml, mainTop + mainHeight + Math.floor(panelGap / 2), pw, 1);
  }

  // Render missing-observation spans independently of channel extrema. Never
  // infer gaps from the spacing of points selected by the min/max envelope.
  if (useBinaryEnvelope && binaryEnvelope.sampleTiming && !arrayOnly) {
    var gapTiming = binaryEnvelope.sampleTiming;
    var gapColumns = gapTiming.columns;
    ctx.save();
    ctx.beginPath(); ctx.rect(ml, mt, pw, ph); ctx.clip();
    ctx.fillStyle = 'rgba(128,128,128,0.22)';
    for (var column = 0; column < gapColumns.length;) {
      if (!gapColumns[column]) { column++; continue; }
      var gapFirst = column++;
      while (column < gapColumns.length && gapColumns[column]) column++;
      var gapSpan = gapTiming.endMs - gapTiming.startMs;
      var gapLeft = tx((gapTiming.startMs + gapSpan * gapFirst / gapColumns.length) / 1000 - binaryTimeOrigin);
      var gapRight = tx((gapTiming.startMs + gapSpan * column / gapColumns.length) / 1000 - binaryTimeOrigin);
      ctx.fillRect(gapLeft, mt, gapRight - gapLeft, ph);
    }
    ctx.restore();
  }

  var names = sortedFieldNames().slice().sort(function(a,b){return curveRank(a)-curveRank(b);});
  for (var ni = 0; ni < names.length; ni++) {
    var name = names[ni];
    var meta = FIELDS[name];
    var envelopeChannelRange = getBinaryEnvelopeChannelRange(name);
    if (!meta.visible || (!meta.isArraySnapshot && meta.ringBuf.count < 1 && !envelopeChannelRange) ||
        (meta.isArraySnapshot && (!meta.arrayValues || meta.arrayValues.length < 2))) continue;

    var curveTop = workspacePanels ? panelForSignal(name).top : splitActive && name === splitChannelName ? splitTop : mainTop;
    var curveHeight = workspacePanels ? panelForSignal(name).height : splitActive && name === splitChannelName ? splitHeight : mainHeight;
    ctx.save();
    ctx.beginPath();
    ctx.rect(ml, curveTop, pw, curveHeight);
    ctx.clip();

    if (/^#[0-9a-fA-F]{6}$/.test(signalStyle(name).color || '')) meta.color = signalStyle(name).color;
    ctx.strokeStyle = meta.color;
    var pointsOnly = signalStyle(name).renderMode === 'points';
    var pointSize = curveRank(name) ? 5 : 3;
    ctx.fillStyle = meta.color;
    ctx.lineWidth = name === focusedCurve ? 4 : signalStyle(name).emphasis ? 3 : 1.5;
    ctx.beginPath();
    var started = false;
    var ring = meta.ringBuf;
    if (meta.isArraySnapshot) {
      var arrayValues = meta.arrayValues;
      for (var arrayIndex = 0; arrayIndex < arrayValues.length; arrayIndex++) {
        var arrayX = ml + (arrayIndex / Math.max(1, arrayValues.length - 1)) * pw;
        var arrayY = tyForChannel(arrayValues[arrayIndex], name);
        if (!Number.isFinite(arrayY)) { started = false; continue; }
        if (pointsOnly) drawCurvePoint(ctx,name,arrayX,arrayY,pointSize,curveTop,curveHeight);
        else if (arrayIndex === 0) { ctx.moveTo(arrayX, arrayY); started = true; }
        else ctx.lineTo(arrayX, arrayY);
      }
      if (!pointsOnly) { ctx.stroke(); if (curvePick) pickStroke(ctx,name,curveTop,curveHeight); }
      ctx.restore();
      continue;
    }
    var envelopeChannel = binaryChannelIndex[name];
    if (useBinaryEnvelope && envelopeChannel !== undefined) {
      var envelopeStart = binaryEnvelope.offsets[envelopeChannel];
      var envelopeEnd = binaryEnvelope.offsets[envelopeChannel + 1];
      var previousSegment = -1;
      for (var envelopePoint = envelopeStart; envelopePoint < envelopeEnd; envelopePoint++) {
        if (binaryEnvelope.sampleTiming) {
          var pointSegment = binaryEnvelope.sampleTiming.segmentIds[envelopePoint];
          if (pointSegment !== previousSegment) started = false;
          previousSegment = pointSegment;
        }
        var timeIndex = binaryEnvelope.timeIndices[envelopePoint];
        var envelopeTime = binaryEnvelope.times[timeIndex] / 1000 - binaryTimeOrigin;
        var envelopeX = tx(envelopeTime);
        var envelopeY = tyForChannel(binaryEnvelope.values[envelopePoint], name);
        if (!Number.isFinite(envelopeY)) { started = false; continue; }
        if (envelopeX < ml - 10 || envelopeX > ml + pw + 10) continue;
        if (pointsOnly) drawCurvePoint(ctx,name,envelopeX,envelopeY,pointSize,curveTop,curveHeight);
        else if (!started) {
          // Keep isolated observed points visible between two unknown spans.
          if (binaryEnvelope.sampleTiming) ctx.fillRect(envelopeX-1,envelopeY-1,2,2);
          ctx.moveTo(envelopeX, envelopeY); started = true;
        }
        else ctx.lineTo(envelopeX, envelopeY);
      }
    } else {
      var ringStart = 0;
      var ringEnd = ring.count;
      var ringStep = 1;
      if (IS_SUPERWATCH_MODE && paused) {
        ringStart = Math.max(0, ring.lowerBoundTime(tMin) - 1);
        ringEnd = Math.min(ring.count, ring.lowerBoundTime(tMax) + 1);
        ringStep = Math.max(1, Math.ceil((ringEnd - ringStart) / Math.max(2, Math.floor(pw))));
      }
      for (var i = ringStart; i < ringEnd; i += ringStep) {
        var sx = tx(ring.timeAt(i)), sy = tyForChannel(ring.valueAt(i), name);
        if (!Number.isFinite(sy)) { started = false; continue; }
        if (sx < ml - 10 || sx > ml + pw + 10) continue;
        if (pointsOnly) drawCurvePoint(ctx,name,sx,sy,pointSize,curveTop,curveHeight);
        else if (!started) { ctx.moveTo(sx, sy); started = true; }
        else ctx.lineTo(sx, sy);
      }
    }
    if (!pointsOnly) { ctx.stroke(); if (curvePick) pickStroke(ctx,name,curveTop,curveHeight); }
    ctx.restore();
  }

  // Per-channel Y labels at right edge of chart, staggered to avoid overlap
  // Max labels pinned at top, Min labels pinned at bottom, each 14px apart
  for (var ni = 0; !IS_SUPERWATCH_MODE && ni < visChNames.length; ni++) {
    var chName = visChNames[ni];
    var chMeta = FIELDS[chName];
    var chRange = getChannelYRange(chName);
    if (!chRange) continue;
    var rng = chRange.yMax - chRange.yMin;
    var dec = (rng < 10) ? 2 : (rng < 1000 ? 1 : 0);
    ctx.fillStyle = chMeta.color;
    ctx.font = 'bold 10px ' + monoFont;
    ctx.textAlign = 'right';
    var lx = ml + pw - 4;
    // Max label at top area
    ctx.fillText(chRange.yMax.toFixed(dec), lx, mt + 10 + ni * 14);
    // Min label at bottom area
    ctx.fillText(chRange.yMin.toFixed(dec), lx, mt + ph - (visChNames.length - 1 - ni) * 14);
  }

  // Hover probe: vertical dashed line
  if (hoverProbe.active) {
    var probeX = hoverProbe.mx;
    if (probeX >= ml && probeX <= ml + pw) {
      ctx.save();
      ctx.strokeStyle = CROSSHAIR_COLOR;
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(probeX + 0.5, mt);
      ctx.lineTo(probeX + 0.5, mt + ph);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.restore();
    }
  }

  // Trigger level line
  if (triggerSettings.enabled && triggerSettings.source) {
    var triggerPanel = splitActive && triggerSettings.source === splitChannelName
      ? { kind: 'split', name: splitChannelName }
      : { kind: 'main' };
    var trigY = tyForChannel(triggerSettings.level, triggerSettings.source);
    var triggerTop = workspacePanels ? panelForSignal(triggerSettings.source).top : triggerPanel.kind === 'split' ? splitTop : mainTop;
    var triggerBottom = workspacePanels ? triggerTop+panelForSignal(triggerSettings.source).height : triggerPanel.kind === 'split' ? splitTop + splitHeight : mainTop + mainHeight;
    if (trigY >= triggerTop && trigY <= triggerBottom) {
      ctx.save();
      ctx.strokeStyle = '#b53333';
      ctx.lineWidth = 1;
      ctx.setLineDash([6, 4]);
      ctx.beginPath();
      ctx.moveTo(ml, trigY);
      ctx.lineTo(W - mr, trigY);
      ctx.stroke();
      ctx.setLineDash([]);

      ctx.fillStyle = '#b53333';
      ctx.font = 'bold 10px ' + monoFont;
      ctx.textAlign = 'right';
      ctx.fillText('T: ' + triggerSettings.level.toFixed(2), W - mr - 4, trigY - 4);

      ctx.beginPath();
      ctx.moveTo(ml, trigY);
      ctx.lineTo(ml - 8, trigY - 5);
      ctx.lineTo(ml - 8, trigY + 5);
      ctx.closePath();
      ctx.fillStyle = '#b53333';
      ctx.fill();

      ctx.restore();
    }
  }

  // Actual probe-side write timestamps share the sample clock.
  if (IS_SUPERWATCH_MODE && binaryTimeOrigin !== null) {
    ctx.save();
    ctx.strokeStyle = '#e5a128'; ctx.fillStyle = '#e5a128';
    ctx.font = '11px sans-serif'; ctx.textAlign = 'left';
    superwatchWriteEvents.forEach(function(event, index) {
      if (event.time_ms === null || !Number.isFinite(event.time_ms)) return;
      var x = tx(event.time_ms / 1000 - binaryTimeOrigin);
      if (x < ml || x > ml + pw) return;
      ctx.setLineDash([3, 3]); ctx.beginPath();
      ctx.moveTo(x, mt); ctx.lineTo(x, mt + ph); ctx.stroke();
      ctx.setLineDash([]);
      var label = signalLabel(event.path) + ' = ' + String(event.value);
      ctx.fillText(label, Math.min(x + 4, ml + pw - ctx.measureText(label).width), mt + 14 + (index % 3) * 14);
    });
    ctx.restore();
  }

  // Level cursors use the units of each Y axis, including split panes.
  var levelLines = [];
  if (IS_SUPERWATCH_MODE && cursorState.enabled) {
    var panels = workspacePanels || [{id: 'main', top: mainTop, height: mainHeight, range: mainYRange}];
    if (!workspacePanels && splitActive) panels.push({id: splitChannelName, top: splitTop, height: splitHeight, range: splitYRange});
    var paneIds = new Set(panels.map(function(p) { return p.id; }));
    cursorState.levels.forEach(function(_, id) { if (!paneIds.has(id)) cursorState.levels.delete(id); });
    if (!paneIds.has(cursorState.levelPanel)) cursorState.levelPanel = panels[0].id;
    ctx.save();
    panels.forEach(function(p) {
      var min = p.range.yMin, span = p.range.yMax - min;
      if (!(span > 0)) return;
      if (!cursorState.levels.has(p.id)) cursorState.levels.set(p.id, [min + span * 0.7, min + span * 0.3]);
      cursorState.levels.get(p.id).forEach(function(value, index) {
        var y = p.top + p.height * (1 - (value - min) / span);
        if (y < p.top || y > p.top + p.height) return;
        levelLines.push({panel: p, index: index, y: y});
        ctx.strokeStyle = ctx.fillStyle = index ? '#c96442' : '#3898ec';
        ctx.setLineDash([2, 4]);
        ctx.beginPath();
        ctx.moveTo(ml, y);
        ctx.lineTo(ml + pw, y);
        ctx.stroke();
        ctx.textAlign = 'right';
        ctx.fillText('Y' + (index + 1) + '  ' + formatYAxisValue(value, span), ml + pw - 5, Math.max(p.top + 10, y - 3));
      });
    });
    ctx.restore();
  }

  // Measurement cursors A/B
  if (cursorState.enabled && cursorState.a !== null) {
    var cax = tx(cursorState.a.t);
    if (cax >= ml && cax <= ml + pw) {
      ctx.save();
      ctx.strokeStyle = '#3898ec';
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(cax, mt);
      ctx.lineTo(cax, mt + ph);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = '#3898ec';
      ctx.font = 'bold 9px ' + monoFont;
      ctx.textAlign = 'center';
      ctx.fillText('A', cax, mt - 2);
      ctx.restore();
    }
  }
  if (cursorState.enabled && cursorState.b !== null) {
    var cbx = tx(cursorState.b.t);
    if (cbx >= ml && cbx <= ml + pw) {
      ctx.save();
      ctx.strokeStyle = '#c96442';
      ctx.lineWidth = 1;
      ctx.setLineDash([4, 3]);
      ctx.beginPath();
      ctx.moveTo(cbx, mt);
      ctx.lineTo(cbx, mt + ph);
      ctx.stroke();
      ctx.setLineDash([]);
      ctx.fillStyle = '#c96442';
      ctx.font = 'bold 9px ' + monoFont;
      ctx.textAlign = 'center';
      ctx.fillText('B', cbx, mt - 2);
      ctx.restore();
    }
  }
  syncCursorOverlay('cursor-a', cursorState.enabled ? cursorState.a : null, tx, ml, ml + pw);
  syncCursorOverlay('cursor-b', cursorState.enabled ? cursorState.b : null, tx, ml, ml + pw);
  updateCursorReadout();

  updateChartLegend();

  // ============================================================
  // Mouse interactions: tooltip, Y-axis zoom, timeline pan, cursors
  // ============================================================
  canvas.onmousemove = function(e) {
    var rect = canvas.getBoundingClientRect();
    var mx = e.clientX - rect.left;
    var my = e.clientY - rect.top;

    // Cursor dragging
    if (cursorState.dragging) {
      if (typeof cursorState.dragging === 'object') return;
      var hoverT = tMin + (mx - ml) / pw * (tMax - tMin);
      hoverT = Math.max(tMin, Math.min(tMax, hoverT));
      if (cursorState.dragging === 'a') cursorState.a = { t: hoverT };
      else if (cursorState.dragging === 'b') cursorState.b = { t: hoverT };
      updateCursorReadout();
      drawChart();
      return;
    }

    // Follow a picked SuperWatch trace even after the pointer leaves and returns.
    if (focusedCurve && FIELDS[focusedCurve]?.visible) hoverProbe.active = true;
    if (hoverProbe.active) {
      hoverProbe.mx = mx;
      hoverProbe.my = my;
    }

    if (!hoverProbe.active || mx < ml || mx > ml + pw || my < mt || my > mt + ph) {
      tooltip.style.display = 'none';
      if (hoverProbe.active) drawChart();
      return;
    }
    var hoverT = tMin + (mx - ml) / pw * (tMax - tMin);
    var lines = ['<span class="tooltip-row" style="color:var(--dim);font-size:11px">' + escapeHtml(formatTimeAxisValue(hoverT)) + '</span>'];
    var emptyDuration = 0, lastPane = null;
    var hoverNames = IS_SUPERWATCH_MODE ? chartFieldOrder() : Object.keys(FIELDS);
    for (var hoverIndex = 0; hoverIndex < hoverNames.length; hoverIndex++) {
      var k = hoverNames[hoverIndex];
      if (focusedCurve && k !== focusedCurve) continue;
      var hoverRing = FIELDS[k].ringBuf;
      if (!FIELDS[k].visible || (hoverRing.count < 1 && !binaryEnvelope)) continue;
      var hoverSample = IS_SUPERWATCH_MODE && binaryEnvelope
        ? nearestBinaryEnvelopeSample(k, hoverT)
        : hoverRing.nearestSample(hoverT);
      if (!hoverSample && IS_SUPERWATCH_MODE && binaryEnvelope && binaryTimeOrigin !== null) {
        emptyDuration = Math.max(emptyDuration, emptyIntervalMs(binaryChannelIndex[k], (binaryTimeOrigin + hoverT) * 1000));
      }
      var bestY = hoverSample ? hoverSample.value : null;
      var bestDist = hoverSample ? hoverSample.distance : Infinity;
      if (bestY !== null && bestDist < (tMax - tMin) / pw * 15) {
        var watchFormat = IS_SUPERWATCH_MODE && CONFIG.formatWatchValue;
        var tipVal = watchFormat && !supportsIntegerFormats(FIELDS[k])
          ? watchFormat(bestY) : formatTypedValue(bestY, FIELDS[k]);
        if (signalStyle(k).formula) {
          var computed = calculatedValue(k, bestY);
          var computedText = watchFormat ? watchFormat(computed)
            : (Number.isFinite(computed) ? String(Number(computed.toPrecision(8))) : '—');
          tipVal = '原始 / Raw: ' + tipVal + ' · 计算 / Calculated: ' + computedText;
        }
        var enumName = _resolveEnumName(k, bestY);
        if (enumName) tipVal = enumName + ' (' + tipVal + ')';
        if (!focusedCurve && workspacePanels && workspacePanels.length > 1) {
          var hoverPane = panelForSignal(k);
          if (hoverPane !== lastPane) {
            lines.push('<strong class="tooltip-group">' + escapeHtml(hoverPane.name) + '</strong>');
            lastPane = hoverPane;
          }
        }
        lines.push(
          '<span class="tooltip-row">' +
          '<span class="tooltip-swatch" style="background:' + FIELDS[k].color + '"></span>' +
          '<span class="tooltip-label">' + escapeHtml(signalLabel(k)) + ':</span>' +
          '<span class="tooltip-value">' + escapeHtml(tipVal) + '</span>' +
          '</span>'
        );
      }
    }
    if (lines.length === 1 && emptyDuration > 0) {
      lines.push('<span class="tooltip-row">' + (CONFIG.lang === 'en' ? 'No samples' : '此段无采样')
        + ' · ' + formatSampleInterval(emptyDuration) + '</span>');
    }
    if (lines.length) {
      tooltip.innerHTML = lines.join('');
      tooltip.style.display = 'block';
      var tipWidth = tooltip.offsetWidth, tipHeight = tooltip.offsetHeight;
      var left = mx + 12 + tipWidth <= W ? mx + 12 : mx - 12 - tipWidth;
      tooltip.style.left = Math.max(0, Math.min(left, W - tipWidth)) + 'px';
      tooltip.style.top = Math.max(0, Math.min(my - 8, H - tipHeight)) + 'px';
    } else { tooltip.style.display = 'none'; }
    drawChart();
  };
  canvas.onmouseleave = function() { tooltip.style.display = 'none'; hoverProbe.active = false; drawChart(); };

  // Mouse wheel: Y-axis zoom, horizontal zoom for timeline
  canvas.onwheel = function(e) {
    e.preventDefault();
    var rect = canvas.getBoundingClientRect();
    var mx = e.clientX - rect.left;
    var my = e.clientY - rect.top;

    if (e.shiftKey) {
      zoomTimelineAt(e.clientX, e.deltaY);
      return;
    }

    if (IS_SUPERWATCH_MODE) {
      var wheelPanel = getSuperwatchPanelAtY(my);
      zoomVisibleY(
        e.deltaY,
        (my - wheelPanel.top) / Math.max(1, wheelPanel.height),
        wheelPanel
      );
      return;
    }

    if (e.ctrlKey) {
      // Ctrl+wheel: per-channel Y-axis zoom
      var hoverT = tMin + (mx - ml) / pw * (tMax - tMin);
      var closestChannel = null;
      var closestDist = Infinity;
      for (var k in FIELDS) {
        if (!FIELDS[k].visible) continue;
        var zoomRing = FIELDS[k].ringBuf;
        var zoomSample = zoomRing.nearestSample(hoverT);
        if (zoomSample && zoomSample.distance < closestDist) {
          closestDist = zoomSample.distance;
          closestChannel = k;
        }
      }
      if (closestChannel) {
        if (!channelYState[closestChannel]) {
          channelYState[closestChannel] = { zoom: 1, offset: 0, autoRange: true, manualMin: null, manualMax: null };
        }
        var ys = channelYState[closestChannel];
        ys.autoRange = false;
        ys.manualMin = null;
        ys.manualMax = null;
        var yZoomFactor = e.deltaY > 0 ? 0.8 : 1.25;
        ys.zoom = Math.max(0.1, Math.min(100, ys.zoom * yZoomFactor));
        drawChart();
      }
      return;
    }

    // Default wheel: zoom all visible channels' Y together (percentage-based)
    var yZoomFactor = e.deltaY > 0 ? 0.8 : 1.25;
    for (var k in FIELDS) {
      if (!FIELDS[k].visible ||
          (FIELDS[k].isArraySnapshot ? !FIELDS[k].arrayValues || FIELDS[k].arrayValues.length < 2 : FIELDS[k].ringBuf.count < 2)) continue;
      var ys = ensureChannelYState(k);
      ys.autoRange = false;
      ys.manualMin = null;
      ys.manualMax = null;
      ys.zoom = Math.max(0.1, Math.min(100, ys.zoom * yZoomFactor));
    }
    drawChart();
  };

  // Double-click: reset Y zoom
  canvas.ondblclick = function(e) {
    var rect = canvas.getBoundingClientRect();
    var mx = e.clientX - rect.left;
    var my = e.clientY - rect.top;
    if (mx < ml || mx > ml + pw || my < mt || my > mt + ph) return;

    if (IS_SUPERWATCH_MODE) {
      resetPanelY(getSuperwatchPanelAtY(my));
      return;
    }

    if (e.ctrlKey) {
      // Ctrl+double-click: reset everything
      channelYState = {};
    } else {
      // Double-click: reset all channels' Y zoom
      for (var k in channelYState) {
        channelYState[k] = { zoom: 1, offset: 0, autoRange: true, manualMin: null, manualMax: null };
      }
    }
    drawChart();
  };

  // Mouse down: timeline pan, trigger drag, cursor drag, or hover probe
  canvas.onmousedown = function(e) {
    var rect = canvas.getBoundingClientRect();
    var mx = e.clientX - rect.left;
    var my = e.clientY - rect.top;

    // Track left-button down position for click detection
    if (e.button === 0 && mx >= ml && mx <= ml + pw && my >= mt && my <= mt + ph && !e.altKey) {
      probeDownPos = { x: mx, y: my, wasActive: hoverProbe.active };
    } else {
      probeDownPos = null;
    }

    // Cursor A/B drag
    if (cursorState.enabled && mx >= ml && mx <= ml + pw && my >= mt && my <= mt + ph) {
      var hoverT = tMin + (mx - ml) / pw * (tMax - tMin);
      if (cursorState.a && Math.abs(tx(cursorState.a.t) - mx) < 6) {
        cursorState.dragging = 'a'; e.preventDefault(); return;
      }
      if (cursorState.b && Math.abs(tx(cursorState.b.t) - mx) < 6) {
        cursorState.dragging = 'b'; e.preventDefault(); return;
      }
      var level = levelLines.find(function(line) { return Math.abs(line.y - my) < 6; });
      if (level && e.button === 0) {
        cursorState.dragging = {panel: level.panel, index: level.index};
        cursorState.levelPanel = level.panel.id;
        e.preventDefault();
        return;
      }
    }

    // Trigger level line dragging
    if (triggerSettings.enabled && triggerSettings.source) {
      var triggerPanel = splitActive && triggerSettings.source === splitChannelName
        ? { kind: 'split', name: splitChannelName }
        : { kind: 'main' };
      var trigY = tyForChannel(triggerSettings.level, triggerSettings.source);
      var triggerTop = workspacePanels ? panelForSignal(triggerSettings.source).top : triggerPanel.kind === 'split' ? splitTop : mainTop;
      var triggerBottom = workspacePanels ? triggerTop+panelForSignal(triggerSettings.source).height : triggerPanel.kind === 'split' ? splitTop + splitHeight : mainTop + mainHeight;
      if (Math.abs(my - trigY) < 8 && my >= triggerTop && my <= triggerBottom) {
        draggingTrigger = true;
        draggingTriggerPanel = workspacePanels ? panelForSignal(triggerSettings.source) : triggerPanel;
        e.preventDefault();
        return;
      }
    }

    // Timeline hand tools remain horizontal-only.
    if (e.button === 1 || (e.button === 0 && e.altKey)) {
      timelineView.dragging = true;
      timelineView.dragStartX = mx;
      timelineView.dragStartOffset = timelineView.offset;
      e.preventDefault();
      return;
    }

    // Space+left: hand-tool pan (any zoom level)
    if (e.button === 0 && spaceHeld) {
      timelineView.dragging = true;
      timelineView.dragStartX = mx;
      timelineView.dragStartOffset = timelineView.offset;
      e.preventDefault();
      return;
    }

    if (IS_SUPERWATCH_MODE && e.button === 0 && !e.ctrlKey && !e.shiftKey && !e.altKey && !spaceHeld &&
        mx >= ml && mx <= ml + pw && my >= mt && my <= mt + ph) {
      var plotPanel = getSuperwatchPanelAtY(my);
      var plotRange = getPanelYRange(plotPanel);
      if (!plotRange) return;
      var fullTimeline = getFullTimeRange();
      var fullTimelineSpan = fullTimeline.tMax - fullTimeline.tMin;
      var visibleTimelineSpan = fullTimelineSpan / timelineView.zoom;
      var availableTimelineSpan = fullTimelineSpan - visibleTimelineSpan;
      var timelinePanScale = availableTimelineSpan > 0
        ? visibleTimelineSpan / availableTimelineSpan
        : 0;
      axisDrag = {
        mode: 'plot-panel',
        panel: plotPanel,
        startX: e.clientX,
        startY: e.clientY,
        yMin: plotRange.yMin,
        yMax: plotRange.yMax,
        range: plotRange.yMax - plotRange.yMin,
        plotWidth: Math.max(1, pw),
        plotHeight: Math.max(1, plotPanel.height),
        startTimelineOffset: timelineView.offset,
        panTimeline: timelineView.zoom > 1 && timelinePanScale > 0,
        timelinePanScale: timelinePanScale,
        panX: false,
        panY: false,
        moved: false
      };
      e.preventDefault();
      return;
    }

    // Preserve VOFA's plain-left timeline pan when zoomed in.
    if (e.button === 0 && !e.ctrlKey && !e.shiftKey && !spaceHeld && timelineView.zoom > 1 &&
        mx >= ml && mx <= ml + pw && my >= mt && my <= mt + ph) {
      timelineView.dragging = true;
      timelineView.dragStartX = mx;
      timelineView.dragStartOffset = timelineView.offset;
      e.preventDefault();
      return;
    }
  };

  canvas.onmousemove = (function(origFn) {
    return function(e) {
      if (axisDrag && axisDrag.mode === 'plot-panel') return;
      if (cursorState.dragging) {
        if (typeof cursorState.dragging === 'object') return;
        var rect = canvas.getBoundingClientRect();
        var mx = e.clientX - rect.left;
        var hoverT = tMin + (mx - ml) / pw * (tMax - tMin);
        hoverT = Math.max(tMin, Math.min(tMax, hoverT));
        if (cursorState.dragging === 'a') cursorState.a = { t: hoverT };
        else if (cursorState.dragging === 'b') cursorState.b = { t: hoverT };
        updateCursorReadout();
        drawChart();
        return;
      }
      if (draggingTrigger) {
        var rect = canvas.getBoundingClientRect();
        var my = e.clientY - rect.top;
        var triggerTarget = draggingTriggerPanel || { kind: 'main' };
        var triggerRange = getPanelYRange(triggerTarget) || { yMin: yMin, yMax: yMax };
        var triggerTop = triggerTarget.kind === 'workspace' ? triggerTarget.top : triggerTarget.kind === 'split' ? splitTop : mainTop;
        var triggerHeight = triggerTarget.kind === 'workspace' ? triggerTarget.height : triggerTarget.kind === 'split' ? splitHeight : mainHeight;
        var newLevel = triggerRange.yMin +
          (1 - (my - triggerTop) / Math.max(1, triggerHeight)) *
          (triggerRange.yMax - triggerRange.yMin);
        triggerSettings.level = newLevel;
        document.getElementById('trigger-level').value = newLevel.toFixed(2);
        drawChart();
        return;
      }
      if (timelineView.dragging) {
        canvas.style.cursor = 'grabbing';
        var rect = canvas.getBoundingClientRect();
        var mx = e.clientX - rect.left;
        var dx = (mx - timelineView.dragStartX) / pw;
        var full = getFullTimeRange();
        var visibleRange = (full.tMax - full.tMin) / timelineView.zoom;
        var offsetDelta = -dx * visibleRange / (full.tMax - full.tMin);
        timelineView.offset = Math.max(0, Math.min(1, timelineView.dragStartOffset + offsetDelta));
        captureSuperwatchTimelineLag();
        drawChart();
        drawMinimap();
        requestBinaryVisibleRangeAfterTimelineChange();
        return;
      }
      // Show ew-resize cursor when hovering near a measurement cursor line
      if (cursorState.enabled && !cursorState.dragging) {
        var r2 = canvas.getBoundingClientRect();
        var mx2 = e.clientX - r2.left;
        var nearCursor = false;
        if (cursorState.a && Math.abs(tx(cursorState.a.t) - mx2) < 6) nearCursor = true;
        if (cursorState.b && Math.abs(tx(cursorState.b.t) - mx2) < 6) nearCursor = true;
        var nearLevel = mx2 >= ml && mx2 <= ml + pw && levelLines.some(function(line) {
          return Math.abs(e.clientY - r2.top - line.y) < 6;
        });
        canvas.style.cursor = nearCursor ? 'ew-resize' : nearLevel ? 'ns-resize' : (spaceHeld ? 'grab' : '');
      }
      origFn.call(this, e);
    };
  })(canvas.onmousemove);
}

// ============================================================
// Module-scope event listeners (extracted from drawChart to prevent leak)
// ============================================================
addViewerGlobalListener(window, 'mousemove', function(e) {
  var drag = cursorState.dragging;
  if (!drag || typeof drag !== 'object') return;
  var panel = drag.panel;
  var values = cursorState.levels.get(panel.id);
  if (!values) return;
  var ratio = clampAxisOffset((e.clientY - canvas.getBoundingClientRect().top - panel.top) / panel.height);
  values[drag.index] = panel.range.yMax - ratio * (panel.range.yMax - panel.range.yMin);
  drawChart();
});

function isEditableKeyboardTarget(target) {
  if (!(target instanceof Element)) return false;
  return !!target.closest(
    'input, textarea, select, [contenteditable]:not([contenteditable="false"]), [role="textbox"]'
  );
}

addViewerGlobalListener(document, 'keydown', function(e) {
  if (e.key === ' ' && !e.repeat && !isEditableKeyboardTarget(e.target)) {
    spaceHeld = true;
    canvas.style.cursor = 'grab';
    e.preventDefault();
  }
});
addViewerGlobalListener(document, 'keyup', function(e) {
  if (e.key === ' ') {
    spaceHeld = false;
    canvas.style.cursor = '';
  }
});

addViewerGlobalListener(window, 'mouseup', function(e) {
  if (probeDownPos && !timelineView.dragging && !draggingTrigger && !cursorState.dragging) {
    var rect = canvas.getBoundingClientRect();
    var mx = e.clientX - rect.left;
    var my = e.clientY - rect.top;
    var dist = Math.sqrt(Math.pow(mx - probeDownPos.x, 2) + Math.pow(my - probeDownPos.y, 2));
    if (dist < 5) {
      if (IS_SUPERWATCH_MODE) {
        curvePick = { x: mx, y: my, name: '' };
        drawChart();
        focusedCurve = curvePick.name === focusedCurve ? '' : curvePick.name;
        curvePick = null;
        canvas.dataset.focusedCurve = focusedCurve;
        updateChartLegend();
      }
      if (probeDownPos.wasActive && !focusedCurve) {
        hoverProbe.active = false;
        tooltip.style.display = 'none';
      } else {
        hoverProbe.active = true;
        hoverProbe.mx = mx;
        hoverProbe.my = my;
      }
      if (focusedCurve && canvas.onmousemove) canvas.onmousemove(e);
      else drawChart();
    }
  }
  probeDownPos = null;
  draggingTrigger = false;
  draggingTriggerPanel = null;
  timelineView.dragging = false;
  cursorState.dragging = null;
  canvas.style.cursor = spaceHeld ? 'grab' : '';
});

addViewerGlobalListener(window, 'keydown', function(e) {
  if (e.key === 'Escape' && (hoverProbe.active || focusedCurve)) {
    focusedCurve = '';
    canvas.dataset.focusedCurve = '';
    updateChartLegend();
    hoverProbe.active = false;
    tooltip.style.display = 'none';
    drawChart();
  }
});

// ============================================================
// Cursor readout (Task 5I)
// ============================================================
function cursorValueAt(name, t) {
  var sample = IS_SUPERWATCH_MODE ? nearestBinaryEnvelopeSample(name, t) : null;
  return sample ? sample.value : sampleValueAt(FIELDS[name].ringBuf, t);
}

function updateCursorReadout() {
  if (!cursorState.enabled || !cursorState.a || !cursorState.b) {
    cursorReadout.textContent = '';
    if (cursorMeasurePanel) cursorMeasurePanel.style.display = 'none';
    return;
  }
  var dt = Math.abs(cursorState.b.t - cursorState.a.t);
  var freq = dt > 0 ? (1 / dt).toFixed(2) : '-';
  var names = sortedFieldNames();
  var deltaLimit = (window.innerWidth <= 640) ? 2 : 6;

  // Minimap compact readout
  var lines = ['dT=' + dt.toFixed(4) + 's', 'f=' + freq + 'Hz'];
  var levels = cursorState.levels.get(cursorState.levelPanel);
  if (levels) {
    var difference = Math.abs(levels[1] - levels[0]);
    lines.unshift('X1=' + cursorState.a.t.toFixed(4) + 's', 'X2=' + cursorState.b.t.toFixed(4) + 's');
    lines.push('ΔY=' + formatYAxisValue(difference, difference));
  }
  var deltaCount = 0;
  for (var i = 0; i < names.length; i++) {
    var name = names[i];
    var meta = FIELDS[name];
    if (!meta || !meta.visible || !meta.ringBuf || (meta.ringBuf.count < 1 && !binaryEnvelope)) continue;
    var av = cursorValueAt(name, cursorState.a.t);
    var bv = cursorValueAt(name, cursorState.b.t);
    if (av === null || bv === null) continue;
    if (deltaCount >= deltaLimit) {
      lines.push('+' + (names.length - i) + ' ch');
      break;
    }
    lines.push(signalLabel(name) + ' d=' + (bv - av).toFixed(meta.precision || 2));
    deltaCount++;
  }
  cursorReadout.textContent = lines.join('  ');

  // Floating measurement panel
  if (cursorMeasurePanel) {
    var html = '';
    if (IS_SUPERWATCH_MODE) {
      var measures = [['X1', cursorState.a.t.toFixed(4) + 's'], ['X2', cursorState.b.t.toFixed(4) + 's']];
      if (levels) {
        measures.push(['Y1', formatYAxisValue(levels[0], difference)], ['Y2', formatYAxisValue(levels[1], difference)],
          ['ΔY', formatYAxisValue(difference, difference)]);
      }
      measures.forEach(function(entry) {
        html += '<div class="cm-row"><span class="cm-label">' + entry[0] + '</span><span class="cm-value">' + entry[1] + '</span></div>';
      });
    }
    if (cursorState.mode === 'value') {
      // Value mode: emphasize per-channel V@A, V@B, dV
      html += '<div class="cm-row"><span class="cm-label">dT</span><span class="cm-value">' + dt.toFixed(4) + 's</span></div>';
      html += '<div class="cm-divider"></div>';
      var vc = 0;
      for (var j = 0; j < names.length; j++) {
        var vn = names[j];
        var vm = FIELDS[vn];
        if (!vm || !vm.visible || !vm.ringBuf || (vm.ringBuf.count < 1 && !binaryEnvelope)) continue;
        var va = cursorValueAt(vn, cursorState.a.t);
        var vb = cursorValueAt(vn, cursorState.b.t);
        if (va === null || vb === null) continue;
        if (vc >= deltaLimit) break;
        var prec = vm.precision || 2;
        html += '<div class="cm-row">';
        html += '<span class="cm-label" style="color:' + vm.color + '">' + escapeHtml(signalLabel(vn)) + '</span>';
        html += '<span class="cm-value">A:' + va.toFixed(prec) + ' B:' + vb.toFixed(prec) + ' dV:' + (vb - va).toFixed(prec) + '</span>';
        html += '</div>';
        vc++;
      }
    } else {
      // Time mode (default): dT, frequency, per-channel delta
      html += '<div class="cm-row"><span class="cm-label">dT</span><span class="cm-value">' + dt.toFixed(4) + 's</span></div>';
      html += '<div class="cm-row"><span class="cm-label">freq</span><span class="cm-value">' + freq + 'Hz</span></div>';
      html += '<div class="cm-divider"></div>';
      var tc = 0;
      for (var k = 0; k < names.length; k++) {
        var tn = names[k];
        var tm = FIELDS[tn];
        if (!tm || !tm.visible || !tm.ringBuf || (tm.ringBuf.count < 1 && !binaryEnvelope)) continue;
        var ta = cursorValueAt(tn, cursorState.a.t);
        var tb = cursorValueAt(tn, cursorState.b.t);
        if (ta === null || tb === null) continue;
        if (tc >= deltaLimit) break;
        html += '<div class="cm-row">';
        html += '<span class="cm-label" style="color:' + tm.color + '">' + escapeHtml(signalLabel(tn)) + '</span>';
        html += '<span class="cm-value">d=' + (tb - ta).toFixed(tm.precision || 2) + '</span>';
        html += '</div>';
        tc++;
      }
    }
    cursorMeasurePanel.innerHTML = html;
    cursorMeasurePanel.style.display = 'block';
  }
}

function sampleValueAt(ringBuf, t) {
  var count = ringBuf ? ringBuf.count : 0;
  if (count < 1) return null;
  var firstTime = ringBuf.timeAt(0);
  if (t <= firstTime) return ringBuf.valueAt(0);
  var lastIndex = count - 1;
  var lastTime = ringBuf.timeAt(lastIndex);
  if (t >= lastTime) return ringBuf.valueAt(lastIndex);

  // Ring timestamps are logical-order monotonic. Find the first sample at or
  // after t without materializing point objects, then compare its predecessor.
  var low = 1, high = lastIndex;
  while (low < high) {
    var mid = low + ((high - low) >> 1);
    if (ringBuf.timeAt(mid) < t) low = mid + 1;
    else high = mid;
  }
  var before = low - 1;
  return (t - ringBuf.timeAt(before) <= ringBuf.timeAt(low) - t)
    ? ringBuf.valueAt(before)
    : ringBuf.valueAt(low);
}

function syncCursorOverlay(id, cursor, tx, leftBound, rightBound) {
  var el = document.getElementById(id);
  if (!el) return;
  if (!cursor) {
    el.style.display = 'none';
    return;
  }
  var x = tx(cursor.t);
  if (!Number.isFinite(x) || x < leftBound || x > rightBound) {
    el.style.display = 'none';
    return;
  }
  el.style.display = 'block';
  el.style.left = x + 'px';
}

// ============================================================
// Minimap (Task 5I)
// ============================================================
function drawMinimap() {
  resizeMinimap();
  var W = minimapCanvas.clientWidth;
  var H = minimapCanvas.clientHeight;
  if (W <= 0 || H <= 0) return;

  minimapCtx.clearRect(0, 0, W, H);

  var full = getFullTimeRange();
  var range = full.tMax - full.tMin;
  if (range <= 0) return;

  function mtx(v) { return (v - full.tMin) / range * W; }

  // Draw data traces
  var names = sortedFieldNames();
  var useBinaryEnvelope = IS_BINARY_WAVEFORM_MODE && binaryEnvelope;
  minimapCtx.globalAlpha = 0.4;
  for (var ni = 0; ni < names.length; ni++) {
    var meta = FIELDS[names[ni]];
    var replayOverview = replaySession && replaySession.overview[names[ni]];
    if (replayOverview && signalStyle(names[ni]).formula) replayOverview = replayOverview.map(function(point) { return [point[0], calculatedValue(names[ni], point[1]), point[2]]; }).filter(function(point) { return Number.isFinite(point[1]); });
    if (meta.visible && replayOverview && replayOverview.length) {
      var overviewMin = Infinity, overviewMax = -Infinity;
      replayOverview.forEach(function(point) { overviewMin = Math.min(overviewMin, point[1]); overviewMax = Math.max(overviewMax, point[1]); });
      minimapCtx.strokeStyle = meta.color; minimapCtx.lineWidth = 1; minimapCtx.beginPath();
      replayOverview.forEach(function(point, index) {
        var x = mtx(point[0]), y = H - (point[1] - overviewMin) / (overviewMax - overviewMin || 1) * (H - 4) - 2;
        if (index === 0 || point[2] !== replayOverview[index - 1][2]) minimapCtx.moveTo(x, y); else minimapCtx.lineTo(x, y);
      });
      minimapCtx.stroke(); continue;
    }
    if (!meta.visible || (!meta.isArraySnapshot && meta.ringBuf.count < 2) ||
        (meta.isArraySnapshot && (!meta.arrayValues || meta.arrayValues.length < 2))) continue;
    var pointsOnly = signalStyle(names[ni]).renderMode === 'points';
    minimapCtx.fillStyle = meta.color;
    minimapCtx.strokeStyle = meta.color;
    minimapCtx.lineWidth = 1;
    minimapCtx.beginPath();
    var ring = meta.ringBuf;
    var started = false;
    var bufMin = meta.isArraySnapshot ? Math.min.apply(null, meta.arrayValues) : (Number.isFinite(meta.ringBuf._min) ? meta.ringBuf._min : 0);
    var bufMax = meta.isArraySnapshot ? Math.max.apply(null, meta.arrayValues) : (Number.isFinite(meta.ringBuf._max) ? meta.ringBuf._max : 1);
    if (signalStyle(names[ni]).formula) { var convertedRange = calculatedRange(names[ni]); bufMin = convertedRange.min; bufMax = convertedRange.max; }
    var yRange = bufMax - bufMin || 1;
    if (meta.isArraySnapshot) {
      for (var arrayPoint = 0; arrayPoint < meta.arrayValues.length; arrayPoint++) {
        var arrayPx = arrayPoint / Math.max(1, meta.arrayValues.length - 1) * W;
        var arrayPy = H - ((calculatedValue(names[ni], meta.arrayValues[arrayPoint]) - bufMin) / yRange) * (H - 4) - 2;
        if (!Number.isFinite(arrayPy)) { started = false; continue; }
        if (pointsOnly) minimapCtx.fillRect(arrayPx-1,arrayPy-1,2,2);
        else if (!started) { minimapCtx.moveTo(arrayPx, arrayPy); started = true; }
        else minimapCtx.lineTo(arrayPx, arrayPy);
      }
      if (!pointsOnly) minimapCtx.stroke();
      continue;
    }
    var minimapChannel = binaryChannelIndex[names[ni]];
    if (useBinaryEnvelope && minimapChannel !== undefined) {
      var minimapStart = binaryEnvelope.offsets[minimapChannel];
      var minimapEnd = binaryEnvelope.offsets[minimapChannel + 1];
      for (var minimapPoint = minimapStart; minimapPoint < minimapEnd; minimapPoint++) {
        var ids = binaryEnvelope.sampleTiming && binaryEnvelope.sampleTiming.segmentIds;
        if (ids && ids[minimapPoint] !== ids[minimapPoint - 1]) started = false;
        var minimapTimeIndex = binaryEnvelope.timeIndices[minimapPoint];
        var minimapTime = binaryEnvelope.times[minimapTimeIndex] / 1000 - binaryTimeOrigin;
        var envelopePx = mtx(minimapTime);
        var envelopePy = H - ((calculatedValue(names[ni], binaryEnvelope.values[minimapPoint]) - bufMin) / yRange) * (H - 4) - 2;
        if (!Number.isFinite(envelopePy)) { started = false; continue; }
        if (pointsOnly) minimapCtx.fillRect(envelopePx-1,envelopePy-1,2,2);
        else if (!started) { minimapCtx.moveTo(envelopePx, envelopePy); started = true; }
        else minimapCtx.lineTo(envelopePx, envelopePy);
      }
    } else {
      // Downsample for minimap performance
      var step = Math.max(1, Math.floor(ring.count / W));
      for (var i = 0; i < ring.count; i += step) {
        var px = mtx(ring.timeAt(i));
        var py = H - ((calculatedValue(names[ni], ring.valueAt(i)) - bufMin) / yRange) * (H - 4) - 2;
        if (!Number.isFinite(py)) { started = false; continue; }
        if (pointsOnly) minimapCtx.fillRect(px-1,py-1,2,2);
        else if (!started) { minimapCtx.moveTo(px, py); started = true; }
        else minimapCtx.lineTo(px, py);
      }
    }
    if (!pointsOnly) minimapCtx.stroke();
  }
  minimapCtx.globalAlpha = 1;

  // Viewport indicator
  var vis = getVisibleTimeRange();
  var vpLeft = mtx(vis.tMin);
  var vpRight = mtx(vis.tMax);
  var vpWidth = Math.max(1, vpRight - vpLeft);

  var vpEl = document.getElementById('minimap-viewport');
  vpEl.style.left = vpLeft + 'px';
  vpEl.style.width = vpWidth + 'px';
}

// Minimap events — registered once (outside drawMinimap to avoid listener leak)
(function initMinimapEvents() {
  var drag = null;
  var vpEl = document.getElementById('minimap-viewport');

  function fractions() {
    var full = getFullTimeRange(), visible = getVisibleTimeRange(), total = full.tMax - full.tMin;
    if (!(total > 0)) return null;
    return {start: clampAxisOffset((visible.tMin - full.tMin) / total), end: clampAxisOffset((visible.tMax - full.tMin) / total)};
  }
  function moveViewport(bounds, edge, dx) {
    var start = bounds.start, end = bounds.end, minSpan = 1 / MAX_TIMELINE_ZOOM;
    if (edge === 'start') start = Math.max(0, Math.min(end - Math.min(minSpan, end), start + dx));
    else if (edge === 'end') end = Math.min(1, Math.max(start + Math.min(minSpan, 1 - start), end + dx));
    else {
      dx = Math.max(-start, Math.min(1 - end, dx));
      start += dx;
      end += dx;
    }
    var span = end - start;
    if (!(span > 0)) return;
    if (IS_SUPERWATCH_MODE && edge) {
      var full = getFullTimeRange();
      superwatchTimelineUserAdjusted = true;
      superwatchTimelineSpan = span >= 1 ? Infinity : span * (full.tMax - full.tMin);
    }
    timelineView.zoom = 1 / span;
    timelineView.offset = span >= 1 ? 1 : clampAxisOffset(start / (1 - span));
    captureSuperwatchTimelineLag();
    drawChart();
    drawMinimap();
    requestBinaryVisibleRangeAfterTimelineChange();
  }

  vpEl.onmousedown = function(e) {
    var bounds = fractions();
    if (!bounds || e.button !== 0) return;
    drag = {bounds: bounds, x: e.clientX, edge: e.target.dataset.edge};
    e.preventDefault();
    e.stopPropagation();
  };
  vpEl.onkeydown = function(e) {
    if (!e.target.dataset.edge || (e.key !== 'ArrowLeft' && e.key !== 'ArrowRight')) return;
    var bounds = fractions();
    if (!bounds) return;
    e.preventDefault();
    var step = (bounds.end - bounds.start) / (e.shiftKey ? 10 : 100);
    moveViewport(bounds, e.target.dataset.edge, e.key === 'ArrowLeft' ? -step : step);
  };

  addViewerGlobalListener(window, 'mousemove', function(e) {
    if (!drag) return;
    var width = minimapCanvas.getBoundingClientRect().width;
    if (width > 0) moveViewport(drag.bounds, drag.edge, (e.clientX - drag.x) / width);
  });
  addViewerGlobalListener(window, 'mouseup', function() { drag = null; });

  minimapCanvas.onclick = function(e) {
    if (drag || timelineView.zoom <= 1) return;
    var rect = minimapCanvas.getBoundingClientRect();
    var mx = e.clientX - rect.left;
    var full = getFullTimeRange();
    var range = full.tMax - full.tMin;
    if (range <= 0) return;
    var W = minimapCanvas.clientWidth;
    var clickT = full.tMin + (mx / W) * range;
    var visibleRange = range / timelineView.zoom;
    timelineView.offset = Math.max(0, Math.min(1, (clickT - full.tMin - visibleRange / 2) / (range - visibleRange)));
    captureSuperwatchTimelineLag();
    drawChart();
    drawMinimap();
    requestBinaryVisibleRangeAfterTimelineChange();
  };
})();

// ============================================================
// UI updates
// ============================================================
function updateUI() {
  var total = 0, count = 0;
  for (var k in FIELDS) { total += FIELDS[k].ringBuf.count; count++; }
  // SuperWatch keeps history in the Worker and only one latest row on the UI thread.
  var points = IS_SUPERWATCH_MODE && binaryLastSequence !== null
    ? binaryBufferedSamples : (count ? Math.floor(total/count) : 0);
  var arrayOnly = getArrayOnlySnapshot();
  if (arrayOnly) points = arrayOnly.arrayValues.length;
  document.getElementById('pts-count').textContent = points + ' pts';

  var sel = document.getElementById('var-selector');
  var existing = {};
  sel.querySelectorAll('.chip').forEach(function(c) { existing[c.dataset.name] = c; });
  var names = sortedFieldNames();
  for (var i = 0; i < names.length; i++) {
    var name = names[i];
    var meta = FIELDS[name];
    var chip = existing[name];
    if (!chip) {
      chip = document.createElement('span');
      chip.className = 'chip active';
      chip.dataset.name = name;
      chip.textContent = name;
      chip.onclick = (function(n, el) { return function() { toggleField(n, el); }; })(name, chip);
      sel.appendChild(chip);
      existing[name] = chip;
    }
    chip.classList.toggle('active', meta.visible);
  }
}

function toggleField(name, chipEl) {
  var meta = FIELDS[name];
  if (!meta) return;
  setChannelVisible(name, !meta.visible);
}

function renderInspectorNode(node, depth) {
  if (!node) return '';
  var pad = new Array((depth || 0) + 1).join('  ');
  var label = pad + (node.name || '-') + ' : ' + (node.type || node.kind || '-');
  if (node.value !== undefined) label += ' = ' + String(node.value);
  if (node.kind === 'bitfield') label += ' [bit ' + node.bit_offset + ':' + node.bit_size + ']';
  var lines = [label];
  var children = node.children || [];
  for (var i = 0; i < children.length; i++) lines.push(renderInspectorNode(children[i], (depth || 0) + 1));
  return lines.join('\n');
}

function showInspectorTree(tree) {
  var panel = document.getElementById('inspector-panel');
  if (!panel) return;
  panel.textContent = renderInspectorNode(tree, 0) || t('no_inspector_data');
  panel.classList.add('visible');
  panel.setAttribute('aria-hidden', 'false');
}

function superwatchAddName(name) {
  if (replaySession) return;
  name = String(name || '').trim();
  if (!name) return;
  fetch(API_SW + 'add', {
    method: 'POST',
    headers: {'Content-Type': 'application/json'},
    body: JSON.stringify({name: name})
  })
    .then(function(r){ return r.json(); })
    .then(function(d){
      if (d.item && d.item.name) {
        delete _removedChannels[d.item.name];
        var meta = {};
        meta[d.item.name] = d.item;
        applyChannelMetadata(meta, false);
        updateUI();
      } else if (d.item && d.item.error) {
        showControlError(superwatchErrorMessage(d.item.error, name));
      } else if (d.error) {
        showControlError(superwatchErrorMessage(d.error, name));
      }
    })
    .catch(function(err){
      showControlError(superwatchErrorMessage(err && err.message, name));
    });
}

function downloadJSON(filename, data) {
  var blob = new Blob([JSON.stringify(data, null, 2)], { type: 'application/json;charset=utf-8' });
  var url = URL.createObjectURL(blob);
  var a = document.createElement('a');
  a.href = url;
  a.download = filename;
  document.body.appendChild(a);
  a.click();
  document.body.removeChild(a);
  URL.revokeObjectURL(url);
}

function saveProject() {
  downloadJSON('jscope_project.json', serializeState());
}

function loadProjectFile(file) {
  if (!file) return;
  var reader = new FileReader();
  reader.onload = function() {
    deserializeState(String(reader.result || ''));
  };
  reader.readAsText(file);
}

document.getElementById('watch-columns-btn').addEventListener('click', function(e) {
  var menu = document.getElementById('watch-columns-menu');
  if (!menu) return;
  menu.classList.toggle('visible');
  menu.setAttribute('aria-hidden', menu.classList.contains('visible') ? 'false' : 'true');
  e.stopPropagation();
});

addViewerGlobalListener(document, 'click', function(e) {
  var menu = document.getElementById('watch-columns-menu');
  if (!menu || !menu.classList.contains('visible')) return;
  if (menu.contains(e.target) || e.target.id === 'watch-columns-btn') return;
  menu.classList.remove('visible');
  menu.setAttribute('aria-hidden', 'true');
});

function getSelectedThresholdChannel() {
  var sel = document.getElementById('threshold-channel');
  return sel ? sel.value : '';
}

function setInputNumber(id, value) {
  var input = document.getElementById(id);
  if (!input) return;
  input.value = (value === null || value === undefined) ? '' : String(value);
}

function readInputNumber(id) {
  var input = document.getElementById(id);
  return input ? parseNullableNumber(input.value) : null;
}

function populateThresholdChannels(preferred) {
  var sel = document.getElementById('threshold-channel');
  if (!sel) return;
  var names = sortedFieldNames();
  var current = preferred || sel.value || names[0] || '';
  sel.innerHTML = '';
  for (var i = 0; i < names.length; i++) {
    var opt = document.createElement('option');
    opt.value = names[i];
    opt.textContent = names[i];
    sel.appendChild(opt);
  }
  if (current && FIELDS[current]) sel.value = current;
}

function loadThresholdForm(name) {
  var meta = FIELDS[name];
  var t = meta ? normalizeThresholds(meta.thresholds) : null;
  setInputNumber('threshold-warn-low', t && t.warnLow);
  setInputNumber('threshold-warn-high', t && t.warnHigh);
  setInputNumber('threshold-alarm-low', t && t.alarmLow);
  setInputNumber('threshold-alarm-high', t && t.alarmHigh);
}

function openThresholdDialog() {
  populateThresholdChannels(selectedChannel);
  loadThresholdForm(getSelectedThresholdChannel());
  var overlay = document.getElementById('threshold-overlay');
  overlay.setAttribute('aria-hidden', 'false');
  overlay.classList.add('visible');
}

function closeThresholdDialog() {
  var overlay = document.getElementById('threshold-overlay');
  overlay.setAttribute('aria-hidden', 'true');
  overlay.classList.remove('visible');
}

function applyThresholdDialog() {
  var name = getSelectedThresholdChannel();
  if (!name || !FIELDS[name]) return;
  FIELDS[name].thresholds = normalizeThresholds({
    warnLow: readInputNumber('threshold-warn-low'),
    warnHigh: readInputNumber('threshold-warn-high'),
    alarmLow: readInputNumber('threshold-alarm-low'),
    alarmHigh: readInputNumber('threshold-alarm-high')
  });
  updateWatchTable();
  closeThresholdDialog();
}

function clearThresholdDialog() {
  var name = getSelectedThresholdChannel();
  if (name && FIELDS[name]) FIELDS[name].thresholds = null;
  loadThresholdForm(name);
  updateWatchTable();
}

// ============================================================
// Trigger system
// ============================================================
function updateTriggerStateBadge() {
  var badge = document.getElementById('trigger-state-badge');
  var stateMap = {
    idle:      { text: 'Idle',      cls: 'trigger-state-idle' },
    armed:     { text: 'Armed',     cls: 'trigger-state-armed' },
    triggered: { text: 'Triggered', cls: 'trigger-state-triggered' },
    done:      { text: 'Done',      cls: 'trigger-state-done' }
  };
  var info = stateMap[triggerSettings.state] || stateMap.idle;
  badge.textContent = info.text;
  badge.className = info.cls;
}

function updateTriggerSourceOptions() {
  var sel = document.getElementById('trigger-source');
  var current = sel.value;
  var names = sortedFieldNames();
  sel.innerHTML = '<option value="">--</option>';
  for (var i = 0; i < names.length; i++) {
    var opt = document.createElement('option');
    opt.value = names[i];
    opt.textContent = names[i];
    sel.appendChild(opt);
  }
  if (current && FIELDS[current]) {
    sel.value = current;
  }
}

function armTrigger() {
  clearTimeout(triggerRearmTimer);
  triggerRearmTimer = null;
  singleTriggerCaptureFrozen = false;
  requestBinaryDetail(true);
  triggerSettings.state = 'armed';
  preTriggerBuffer = [];
  postTriggerRemaining = 0;
  lastTriggerValue = null;
  triggerCaptureData = {};
  updateTriggerStateBadge();

  if (autoTimeout) { clearTimeout(autoTimeout); autoTimeout = null; }
  if (triggerSettings.mode === 'auto') {
    autoTimeout = setTimeout(function() {
      if (triggerSettings.state === 'armed') {
        forceTrigger();
      }
    }, 2000);
  }

  document.getElementById('trigger-force-btn').classList.add('visible');
}

function forceTrigger() {
  triggerSettings.state = 'triggered';
  postTriggerRemaining = triggerSettings.preTriggerSamples;
  triggerCaptureData = {};
  copyBufferedTriggerPoints(preTriggerBuffer);
  updateTriggerStateBadge();
  document.getElementById('trigger-force-btn').classList.remove('visible');
}

function resetTrigger() {
  clearTimeout(triggerRearmTimer);
  triggerRearmTimer = null;
  requestBinaryDetail(false);
  triggerSettings.state = 'idle';
  preTriggerBuffer = [];
  postTriggerRemaining = 0;
  lastTriggerValue = null;
  triggerCaptureData = {};
  if (autoTimeout) { clearTimeout(autoTimeout); autoTimeout = null; }
  updateTriggerStateBadge();
  document.getElementById('trigger-force-btn').classList.remove('visible');
}

function checkTrigger(point) {
  if (!triggerSettings.enabled) return true;
  if (triggerSettings.state === 'done') {
    if (triggerSettings.mode === 'single') return false;
    armTrigger();
  }
  if (triggerSettings.state === 'idle') return true;

  var val = point[triggerSettings.source];
  if (val === undefined || !Number.isFinite(Number(val))) {
    if (!triggerSettings.source) return true;
    if (triggerSettings.state === 'armed') {
      preTriggerBuffer.push(point);
      if (preTriggerBuffer.length > triggerSettings.preTriggerSamples) {
        preTriggerBuffer.shift();
      }
    }
    return true;
  }

  val = Number(val);

  if (triggerSettings.state === 'armed') {
    var triggered = false;
    if (lastTriggerValue !== null) {
      var edge = triggerSettings.edge;
      var level = triggerSettings.level;
      if (edge === 'rising') {
        triggered = (lastTriggerValue <= level && val > level);
      } else if (edge === 'falling') {
        triggered = (lastTriggerValue >= level && val < level);
      } else if (edge === 'both') {
        triggered = (lastTriggerValue <= level && val > level) ||
                    (lastTriggerValue >= level && val < level);
      }
    }
    lastTriggerValue = val;

    if (triggered) {
      triggerSettings.state = 'triggered';
      postTriggerRemaining = triggerSettings.preTriggerSamples;
      triggerCaptureData = {};
      copyBufferedTriggerPoints(preTriggerBuffer);
      appendTriggerPoint(point);
      if (autoTimeout) { clearTimeout(autoTimeout); autoTimeout = null; }
      updateTriggerStateBadge();
      document.getElementById('trigger-force-btn').classList.remove('visible');
    } else {
      preTriggerBuffer.push(point);
      if (preTriggerBuffer.length > triggerSettings.preTriggerSamples) preTriggerBuffer.shift();
    }
    return true;
  }

  if (triggerSettings.state === 'triggered') {
    appendTriggerPoint(point);
    postTriggerRemaining--;
    if (postTriggerRemaining <= 0) {
      triggerSettings.state = 'done';
      if (triggerSettings.mode === 'single') {
        requestBinaryDetail(false);
        if (IS_SUPERWATCH_MODE) freezeSingleTriggerCapture();
      }
      updateTriggerStateBadge();
      if (triggerSettings.mode === 'normal' || triggerSettings.mode === 'auto') {
        triggerRearmTimer = setTimeout(function() {
          triggerRearmTimer = null;
          if (triggerSettings.enabled && triggerSettings.state === 'done') armTrigger();
        }, 100);
      }
    }
    return !singleTriggerCaptureFrozen;
  }

  return true;
}

function copyBufferedTriggerPoints(points) {
  for (var i = 0; i < points.length; i++) appendTriggerPoint(points[i]);
}

function freezeSingleTriggerCapture() {
  singleTriggerCaptureFrozen = true;
  binaryEnvelope = null;
  updateSampleTimingStatus();
  binaryExportPending = false;
  var start = Infinity, end = -Infinity, count = 0;
  for (var name in FIELDS) {
    if (!FIELDS.hasOwnProperty(name) || FIELDS[name].isArraySnapshot) continue;
    var points = triggerCaptureData[name] || [];
    var ring = new RingBuffer(Math.max(1, points.length));
    for (var i = 0; i < points.length; i++) ring.push(points[i].t, points[i].y);
    FIELDS[name].ringBuf = ring;
    if (points.length) {
      start = Math.min(start, points[0].t);
      end = Math.max(end, points[points.length - 1].t);
      count = Math.max(count, points.length);
    }
  }
  binaryBufferStart = binaryTimeOrigin + start;
  binaryBufferEnd = binaryTimeOrigin + end;
  binaryBufferedSamples = count;
  preTriggerBuffer = [];
  triggerCaptureData = {};
  resetTimelineView();
  clearFrozenView();
  renderPaused = true;
  updateCollectionUI('paused');
  canvas.dataset.triggerCaptureSamples = String(count);
  drawChart();
  drawMinimap();
  updateUI();
  updateWatchTable();
  // Freeze first so queued summaries/envelopes cannot overwrite the capture.
  // The normal stop path then stops device sampling and closes the transport;
  // on failure it keeps the capture and exposes the error for a stop retry.
  if (!root || viewerKey === CONFIG.mode) stopCollection().catch(function() {});
}

function appendTriggerPoint(point) {
  var t = (point._viewT !== undefined) ? point._viewT : (point._t || 0);
  for (var k in point) {
    if (!point.hasOwnProperty(k) || k[0] === '_') continue;
    if (!triggerCaptureData[k]) triggerCaptureData[k] = [];
    triggerCaptureData[k].push({ t: t, y: Number(point[k]) });
  }
}

// Trigger toolbar event bindings
(function initTriggerUI() {
  var enableBtn = document.getElementById('trigger-enable-btn');
  var forceBtn  = document.getElementById('trigger-force-btn');

  enableBtn.addEventListener('click', function() {
    triggerSettings.enabled = !triggerSettings.enabled;
    enableBtn.classList.toggle('active', triggerSettings.enabled);
    if (triggerSettings.enabled) {
      armTrigger();
    } else {
      resetTrigger();
    }
  });

  forceBtn.addEventListener('click', function() {
    if (triggerSettings.state === 'armed') {
      forceTrigger();
    }
  });

  addViewerGlobalListener(document.getElementById('trigger-source'), 'change', function() {
    triggerSettings.source = this.value;
    if (triggerSettings.enabled) {
      resetTrigger();
      armTrigger();
    }
  });

  document.getElementById('trigger-edge').addEventListener('change', function() {
    triggerSettings.edge = this.value;
  });

  document.getElementById('trigger-level').addEventListener('input', function() {
    triggerSettings.level = parseFloat(this.value) || 0;
    drawChart();
  });

  document.getElementById('trigger-mode').addEventListener('change', function() {
    triggerSettings.mode = this.value;
    if (triggerSettings.enabled) {
      resetTrigger();
      armTrigger();
    }
  });

  document.getElementById('trigger-pretrig').addEventListener('input', function() {
    if (validPreTriggerSamples(this.valueAsNumber)) triggerSettings.preTriggerSamples = this.valueAsNumber;
  });
})();

function validPreTriggerSamples(value) {
  return Number.isInteger(value) && value >= 10 && value <= 50000;
}

// ============================================================
// Cursor toggle (Task 5I)
// ============================================================
(function initCursors() {
  var btn = document.getElementById('btn-cursor-toggle');
  var modeBtn = document.getElementById('btn-cursor-mode');
  btn.addEventListener('click', function() {
    cursorState.enabled = !cursorState.enabled;
    btn.classList.toggle('active', cursorState.enabled);
    modeBtn.style.display = cursorState.enabled ? '' : 'none';
    if (cursorState.enabled) {
      var tr = getVisibleTimeRange();
      var range = tr.tMax - tr.tMin;
      cursorState.a = { t: tr.tMin + range * 0.3 };
      cursorState.b = { t: tr.tMin + range * 0.7 };
    } else {
      cursorState.levels.clear();
      cursorState.levelPanel = null;
      cursorState.a = null;
      cursorState.b = null;
      cursorReadout.textContent = '';
      if (cursorMeasurePanel) cursorMeasurePanel.style.display = 'none';
    }
    drawChart();
  });
  modeBtn.addEventListener('click', function() {
    cursorState.mode = cursorState.mode === 'time' ? 'value' : 'time';
    modeBtn.textContent = cursorState.mode === 'time' ? t('time_mode') : t('value_mode');
    updateCursorReadout();
    drawChart();
  });
})();

// ============================================================
// Keyboard shortcuts
// ============================================================
var helpOpen = false;
addViewerGlobalListener(document, 'keydown', function(e) {
  if (helpOpen || isEditableKeyboardTarget(e.target)) return;
  if (e.key === 'p' || e.key === 'P') {
    if (replaySession) { replaySession.control('toggle'); return; }
    if (CONFIG.workbenchCapture && collectionState !== 'stopped') return CONFIG.workbenchCapture.pause(collectionState !== 'paused');
    if (collectionState === 'running') {
      renderPaused = true;
      updateCollectionUI('paused');
    } else if (collectionState === 'paused') {
      renderPaused = false;
      updateCollectionUI('running');
    }
  }
  if (rawLogPanel && (e.key === 'l' || e.key === 'L') && !e.ctrlKey && !e.metaKey && !e.altKey) {
    e.preventDefault();
    toggleRawLog();
  }
  if (!IS_SUPERWATCH_MODE && e.key === 'e' && (e.ctrlKey || e.metaKey) && !e.altKey) {
    e.preventDefault();
    exportCSV();
  }
  if ((e.key === 'c' || e.key === 'C') && !e.ctrlKey && !e.metaKey && !e.altKey) {
    e.preventDefault();
    document.getElementById('btn-cursor-toggle').click();
  }
});

// -- export button bindings --
document.getElementById('btn-export-csv')?.addEventListener('click', function() { exportCSV(); });
document.getElementById('btn-export-png').addEventListener('click', function() { exportPNG().catch(function() {}); });
document.getElementById('btn-save-project')?.addEventListener('click', function() { saveProject(); });
document.getElementById('btn-load-project')?.addEventListener('click', function() {
  document.getElementById('project-load-input').click();
});
document.getElementById('project-load-input')?.addEventListener('change', function() {
  loadProjectFile(this.files && this.files[0]);
  this.value = '';
});

(function initThresholdDialog() {
  var channelSel = document.getElementById('threshold-channel');
  document.getElementById('btn-thresholds').addEventListener('click', openThresholdDialog);
  document.getElementById('threshold-cancel').addEventListener('click', closeThresholdDialog);
  document.getElementById('threshold-apply').addEventListener('click', applyThresholdDialog);
  document.getElementById('threshold-clear').addEventListener('click', clearThresholdDialog);
  channelSel.addEventListener('change', function() { loadThresholdForm(this.value); });
  document.getElementById('threshold-overlay').addEventListener('click', function(e) {
    if (e.target === this) closeThresholdDialog();
  });
})();

// ============================================================
// Help modal
// ============================================================
(function() {
  var overlay = document.getElementById('help-overlay');
  var btnHelp = document.getElementById('btn-help');
  var btnClose = document.getElementById('help-close-btn');

  function openHelp() {
    helpOpen = true;
    overlay.setAttribute('aria-hidden', 'false');
    overlay.classList.add('visible');
    btnClose.focus();
  }
  function closeHelp() {
    helpOpen = false;
    overlay.setAttribute('aria-hidden', 'true');
    overlay.classList.remove('visible');
    btnHelp.focus();
  }

  btnHelp.addEventListener('click', openHelp);
  btnClose.addEventListener('click', closeHelp);

  overlay.addEventListener('click', function(e) {
    if (e.target === overlay) closeHelp();
  });

  addViewerGlobalListener(document, 'keydown', function(e) {
    if (e.key === 'Escape' && helpOpen) {
      e.preventDefault();
      closeHelp();
    }
  });
})();

// Local display preferences never import a workspace or restore target metadata.
var viewerPreferenceTimer = null;
var viewerPreferences = null;
var viewerPreferencesReady = false;
var viewerProfilePath = null;
var pendingProfilePreferences = null;
function withWatchProfile(value) {
  if (IS_SUPERWATCH_MODE && viewerProfilePath) value.profile = viewerProfilePath;
  return value;
}
function preferenceKey() {
  return CONFIG.viewerSettingsKey || 'mklink.desktop.settings.v1.waveform.' + CONFIG.mode;
}
function saveViewerPreferences(persistProfile) {
  if (replaySession) return;
  if (!IS_SUPERWATCH_MODE || !viewerPreferencesReady) return;
  try {
    var state = serializeState();
    state.interval = restoredInterval === null ? currentInterval : restoredInterval;
    state.timeSpan = superwatchTimelineSpan;
    delete state.workspace;
    delete state.firmwareHash;
    delete state.parserMode;
    state.channels = state.channels.map(function(channel) {
      var display = { name: channel.name };
      ['color', 'format', 'precision', 'thresholds', 'yOffset', 'yZoom', 'yAutoRange', 'yMin', 'yMax'].forEach(function(key) { display[key] = channel[key]; });
      return display;
    });
    // Keep preferences for temporarily absent channels across metadata refreshes.
    var previous = viewerPreferences && Array.isArray(viewerPreferences.channels) ? viewerPreferences.channels : [];
    var current = new Set(state.channels.map(function(ch) { return ch.name; }));
    state.channels = state.channels.concat(previous.filter(function(ch) { return !current.has(ch.name); })).slice(0, 256);
    viewerPreferences = state;
    try { localStorage.setItem(preferenceKey(), JSON.stringify(state)); } catch (_) { /* Browser storage is optional. */ }
    if (persistProfile === true && viewerKey === CONFIG.mode)
      window.dispatchEvent(new CustomEvent('mklink:viewer-preferences', { detail: state }));
  } catch (_) { /* Unavailable storage must not interrupt acquisition. */ }
}
function scheduleViewerPreferences() {
  if (!IS_SUPERWATCH_MODE || !viewerPreferencesReady) return;
  clearTimeout(viewerPreferenceTimer);
  viewerPreferenceTimer = setTimeout(function() { saveViewerPreferences(true); }, 250);
}
function restoreChannelPreferences() {
  if (!IS_SUPERWATCH_MODE || !viewerPreferences) return;
  if (Number.isFinite(Number(viewerPreferences.timeSpan)) && Number(viewerPreferences.timeSpan) > 0) {
    superwatchTimelineSpan = Number(viewerPreferences.timeSpan);
    superwatchTimelineUserAdjusted = true;
  }
  (viewerPreferences.channels || []).forEach(function(ch) {
    if (!ch || typeof ch.name !== 'string' || !Object.prototype.hasOwnProperty.call(FIELDS, ch.name)) return;
    var field = FIELDS[ch.name];
    if (!field) return;
    if (typeof ch.visible === 'boolean') {
      field.visible = ch.visible && (!signalSubset || signalSubset.has(ch.name));
      if (!ch.visible) hiddenChannelNames[ch.name] = true;
    }
    if (typeof ch.color === 'string') field.color = ch.color;
    field.format = normalizeValueFormat(ch.format || 'auto');
    field.precision = Number.isInteger(ch.precision) ? Math.max(0, Math.min(12, ch.precision)) : 2;
    field.thresholds = normalizeThresholds(ch.thresholds);
    channelYState[ch.name] = { zoom: Number(ch.yZoom) > 0 ? Number(ch.yZoom) : 1,
      offset: Number(ch.yOffset) || 0, autoRange: ch.yAutoRange !== false,
      manualMin: parseNullableNumber(ch.yMin), manualMax: parseNullableNumber(ch.yMax) };
  });
}
function applyProfilePreferences(saved, profilePath) {
  if (!IS_SUPERWATCH_MODE || !saved) return;
  if (replaySession) {
    pendingProfilePreferences = {saved: saved, path: profilePath};
    return;
  }
  clearTimeout(viewerPreferenceTimer);
  viewerPreferencesReady = false;
  viewerPreferences = JSON.parse(JSON.stringify(saved));
  viewerProfilePath = profilePath || null;
  watchColumnState = {};
  WATCH_COLUMNS.forEach(function(column) { watchColumnState[column.key] = {width: column.width, visible: column.visible}; });
  Object.keys(FIELDS).forEach(function(name, index) {
    FIELDS[name].color = COLORS[index % COLORS.length];
    FIELDS[name].thresholds = null;
    FIELDS[name].format = 'auto';
    FIELDS[name].precision = 2;
  });
  channelYState = {};
  superwatchTimelineSpan = null;
  superwatchTimelineUserAdjusted = false;
  restoredInterval = saved.interval;
  intervalInput.value = String(restoredInterval);
  intervalDirty = true;
  deserializeState({ channels: [], bufferPoints: saved.bufferPoints,
    globalYView: saved.globalYView, triggerSettings: saved.triggerSettings || {source:'', edge:'rising', level:0, mode:'auto', preTrigger:1000},
    watchColumns: saved.watchColumns });
  restoreChannelPreferences();
  viewerPreferencesReady = true;
}
if (IS_SUPERWATCH_MODE) {
  try {
    var savedPreferences = JSON.parse(localStorage.getItem(preferenceKey()) || 'null');
    if (savedPreferences && Array.isArray(savedPreferences.channels)) {
      savedPreferences.channels = savedPreferences.channels.filter(function(ch) {
        return ch && typeof ch.name === 'string';
      }).slice(0, 256);
      viewerPreferences = savedPreferences;
      if (!CONFIG.workbenchCapture && Number(savedPreferences.interval) >= SUPERWATCH_MIN_INTERVAL && Number(savedPreferences.interval) <= 60) {
        restoredInterval = Number(savedPreferences.interval);
        intervalInput.value = String(restoredInterval);
        intervalDirty = true;
      }
      // Whitelist display settings; never replay a stored shared workspace.
      deserializeState({ channels: [], bufferPoints: savedPreferences.bufferPoints,
        globalYView: savedPreferences.globalYView, triggerSettings: savedPreferences.triggerSettings,
        watchColumns: savedPreferences.watchColumns });
      restoreChannelPreferences();
    }
  } catch (_) { /* Ignore damaged preferences. */ }
  viewerPreferencesReady = true;
  var preferenceHost = document.getElementById('debug-main')?.closest('.waveform-viewer');
  if (preferenceHost) ['change', 'click', 'pointerup', 'wheel', 'keyup'].forEach(function(type) {
    addViewerGlobalListener(preferenceHost, type, scheduleViewerPreferences);
  });
  addViewerGlobalListener(window, 'pagehide', function() { saveViewerPreferences(true); });
  if (viewerKey === CONFIG.mode) window.dispatchEvent(new CustomEvent('mklink:watch-viewer-ready'));
}

// Semantic actions call the same state transitions as the visible controls.
// Only display settings are persisted; acquisition and target writes are never restored.
var semanticNumber = { type: 'number' };
var semanticBoolean = { type: 'boolean' };
var semanticName = { type: 'string', maxLength: 256 };
function semanticObject(properties, required) {
  return { type: 'object', properties: properties, required: required || [], additionalProperties: false };
}
function semanticEnum(values) { return { type: 'string', enum: values }; }
function semanticAction(name, description, properties, required, effect) {
  return { name: 'waveform.' + name, description: description, args: semanticObject(properties || {}, required), effect: effect || 'view' };
}
var semanticActions = [
  semanticAction('pause', 'Pause or resume this panel during acquisition or replay without stopping the device', { paused: semanticBoolean }, ['paused']),
  semanticAction('channels', 'Choose this panel’s signal subset', { names: { type: 'array', items: semanticName, maxItems: 500 } }, ['names']),
  semanticAction('channel', 'Set visibility, color, numeric format and precision', { name: semanticName, visible: semanticBoolean, color: { type: 'string', maxLength: 7 }, format: semanticEnum(['auto', 'dec', 'hex', 'bin']), precision: { type: 'integer', minimum: 0, maximum: 12 } }, ['name']),
  semanticAction('style', 'Override signal presentation in this panel', { name: semanticName, alias: { type: 'string', maxLength: 256 }, color: { type: 'string', maxLength: 7 }, emphasis: semanticBoolean, renderMode: semanticEnum(['line', 'points']), formula: { type: 'string', maxLength: 256 } }, ['name']),
  semanticAction('plot', 'Split, merge or resize plots, or create a replay group and assign a channel to it', { command: semanticEnum(['split', 'merge', 'resize', 'add', 'assign']), label: { type: 'string', maxLength: 128 }, name: semanticName, group: semanticName, height: { type: 'integer', minimum: 100, maximum: 2000 } }, ['command']),
  semanticAction('legend', 'Show or hide the chart legend', { visible: semanticBoolean }, ['visible']),
  semanticAction('column', 'Configure a watch table column', { key: semanticEnum(WATCH_COLUMNS.map(function(c) { return c.key; })), visible: semanticBoolean, width: { type: 'integer', minimum: 44, maximum: 1000 } }, ['key']),
  semanticAction('viewport', 'Set time span in seconds, normalized position, or reset to latest', { span: { type: 'number', minimum: 0.000001, maximum: 86400 }, offset: { type: 'number', minimum: 0, maximum: 1 }, reset: semanticBoolean }),
  semanticAction('y', 'Set global, plot-group or channel Y range, zoom and offset', { name: semanticName, group: semanticName, auto: semanticBoolean, min: semanticNumber, max: semanticNumber, zoom: { type: 'number', minimum: 0.0001, maximum: 10000 }, offset: semanticNumber }),
  semanticAction('buffer', 'Resize this panel’s retained sample buffer', { points: { type: 'integer', minimum: MIN_POINTS, maximum: MAX_BUFFER_POINTS } }, ['points']),
  semanticAction('trigger', 'Configure this panel’s local trigger', { enabled: semanticBoolean, source: { type: 'string', maxLength: 256 }, edge: semanticEnum(['rising', 'falling', 'both']), level: semanticNumber, mode: semanticEnum(['auto', 'normal', 'single']), preTrigger: { type: 'integer', minimum: 10, maximum: 50000 } }),
  semanticAction('trigger.control', 'Arm, force or reset the configured trigger', { command: semanticEnum(['arm', 'force', 'reset']) }, ['command']),
  semanticAction('cursor', 'Configure A/B measurement cursors (positions in seconds)', { enabled: semanticBoolean, mode: semanticEnum(['time', 'value']), a: semanticNumber, b: semanticNumber }),
  semanticAction('threshold', 'Set or clear channel warning and alarm thresholds', { name: semanticName, clear: semanticBoolean, warnLow: semanticNumber, warnHigh: semanticNumber, alarmLow: semanticNumber, alarmHigh: semanticNumber }, ['name']),
  semanticAction('png', 'Export the actual visible waveform canvas as PNG', {}, [], 'file'),
  semanticAction('inspect', 'Read a page of channel configuration, statistics and cursor measurements', { offset: { type: 'integer', minimum: 0, maximum: 10000 }, limit: { type: 'integer', minimum: 1, maximum: 100 } }, [], 'view')
];
if (IS_SUPERWATCH_MODE) semanticActions.push(
  { name: 'superwatch.start', description: 'Start shared device acquisition (all panels)', args: semanticObject({}), effect: 'device' },
  { name: 'superwatch.stop', description: 'Stop shared device acquisition (all panels)', args: semanticObject({}), effect: 'device' },
  { name: 'superwatch.interval', description: 'Set shared device sample interval in seconds', args: semanticObject({ interval: { type: 'number', minimum: SUPERWATCH_MIN_INTERVAL, maximum: 60 } }, ['interval']), effect: 'device' },
  { name: 'superwatch.status', description: 'Read current shared acquisition status from the backend', args: semanticObject({}), effect: 'view' }
);
function validateSemanticValue(schema, value, path) {
  if (schema.type === 'object') {
    if (!value || typeof value !== 'object' || Array.isArray(value)) throw new Error(path + ' must be an object');
    Object.keys(value).forEach(function(key) {
      if (!Object.prototype.hasOwnProperty.call(schema.properties, key)) throw new Error('Unknown argument: ' + path + '.' + key);
      validateSemanticValue(schema.properties[key], value[key], path + '.' + key);
    });
    schema.required.forEach(function(key) { if (!(key in value)) throw new Error('Missing argument: ' + key); });
  } else if (schema.type === 'array') {
    if (!Array.isArray(value) || value.length > schema.maxItems) throw new Error(path + ' must be a bounded array');
    value.forEach(function(item) { validateSemanticValue(schema.items, item, path); });
  } else if (schema.type === 'number' || schema.type === 'integer') {
    if (typeof value !== 'number' || !Number.isFinite(value) || schema.type === 'integer' && !Number.isInteger(value) || schema.minimum !== undefined && value < schema.minimum || schema.maximum !== undefined && value > schema.maximum || schema.exclusiveMinimum !== undefined && value <= schema.exclusiveMinimum) throw new Error('Invalid number: ' + path);
  } else if (typeof value !== schema.type || schema.enum && !schema.enum.includes(value) || schema.minLength && value.length < schema.minLength || schema.maxLength && value.length > schema.maxLength || schema.pattern && !new RegExp(schema.pattern).test(value)) throw new Error('Invalid argument: ' + path);
}
function validateSemanticAction(action, args) {
  var spec = semanticActions.find(function(item) { return item.name === action; });
  if (!spec) throw new Error('Unknown waveform action: ' + action);
  validateSemanticValue(spec.args, args || {}, 'args');
  if (action === 'waveform.pause' && args.paused && !replaySession && acquisitionState !== 'running') throw new Error('Display pause requires running acquisition; start shared acquisition first');
  if (args.name !== undefined && (!args.name || !Object.prototype.hasOwnProperty.call(FIELDS, args.name))) throw new Error('Unknown channel: ' + args.name);
  if (args.color !== undefined && !/^#[0-9a-fA-F]{6}$/.test(args.color)) throw new Error('Invalid channel color');
  if (action === 'waveform.trigger' && args.source && !Object.prototype.hasOwnProperty.call(FIELDS, args.source)) throw new Error('Unknown trigger source: ' + args.source);
  if (action === 'waveform.y' && ((args.min === undefined) !== (args.max === undefined) || args.min !== undefined && args.max <= args.min)) throw new Error('Y range requires min < max');
  if (action === 'waveform.y' && args.group && (!watchWorkspace || !watchWorkspace.panes.some(function(p) { return p.id === args.group; }))) throw new Error('Unknown plot group');
  if (action === 'waveform.y' && args.group && args.name) throw new Error('Choose a channel or a plot group');
  if (action === 'waveform.trigger' && args.preTrigger !== undefined && !validPreTriggerSamples(args.preTrigger)) throw new Error('Invalid pre-trigger sample count');
  if (action === 'waveform.style' && args.formula) {
    if (!window.__mklinkCompileSignalFormula) throw new Error('Formula parser is unavailable');
    window.__mklinkCompileSignalFormula(args.formula);
  }
  if (action === 'waveform.plot') {
    if ((args.command === 'add' || args.command === 'assign') && !replaySession) throw new Error('Open a recording first');
    if (args.command === 'add' && (!args.label?.trim() || watchWorkspace.panes.length >= 128)) throw new Error('Enter a group name, up to 128 groups');
    if (args.command === 'assign' && !binaryChannelNames.includes(args.name)) throw new Error('Unknown replay channel');
    if (args.command === 'split' && !args.name) throw new Error('Signal name is required');
    if (['merge', 'resize', 'assign'].includes(args.command) && (!args.group || !watchWorkspace || !watchWorkspace.panes.some(function(p) { return p.id === args.group; }))) throw new Error('Unknown plot group');
    if (args.command === 'resize' && args.height === undefined) throw new Error('Plot height is required');
  }
  return { valid: true };
}
function panelViewState() {
  var state = serializeState();
  delete state.workspace; delete state.csvExport; delete state.firmwareHash; delete state.parserMode;
  state.channels = state.channels.slice(0, 256).map(function(ch) {
    var display = { name: ch.name };
    if (hiddenChannelNames[ch.name]) display.visible = false;
    if (ch.format !== 'auto') display.format = ch.format;
    if (ch.precision !== 2) display.precision = ch.precision;
    if (ch.thresholds) display.thresholds = ch.thresholds;
    if (ch.yOffset) display.yOffset = ch.yOffset;
    if (ch.yZoom !== 1 && ch.yZoom !== undefined) display.yZoom = ch.yZoom;
    if (ch.yAutoRange === false) { display.yAutoRange = false; display.yMin = ch.yMin; display.yMax = ch.yMax; }
    return display;
  }).filter(function(ch) { return Object.keys(ch).length > 1; });
  if (signalSubsetOverride) state.signals = signalSubset ? Array.from(signalSubset) : null;
  state.timeline = { span: Number.isFinite(superwatchTimelineSpan) ? superwatchTimelineSpan : null, offset: collectionState === 'running' ? null : timelineView.offset, zoom: IS_SUPERWATCH_MODE ? null : timelineView.zoom, lag: superwatchTimelineLag };
  state.plotLayout = localPlotLayout ? JSON.parse(JSON.stringify(localPlotLayout)) : null;
  state.plotY = JSON.parse(JSON.stringify(workspaceY));
  state.signalStyles = JSON.parse(JSON.stringify(panelSignalStyles));
  state.cursor = { enabled: cursorState.enabled, mode: cursorState.mode, a: cursorState.a && cursorState.a.t, b: cursorState.b && cursorState.b.t };
  state.legend = chartLegendVisible;
  state.paused = renderPaused;
  state.intervalInput = Number(intervalInput.value);
  return state;
}
function readSemanticState() {
  return { panelId: viewerKey, mode: CONFIG.mode, ready: true, acquisition: acquisitionState, localPaused: renderPaused,
    ...(replaySession ? { replayPlots: Object.fromEntries(separatedReplayChannels()) } : {}),
    replaying: !!replaySession, triggerState: triggerSettings.state, channels: { total: Object.keys(FIELDS).length, preview: Object.keys(FIELDS).slice(0, 16).map(function(name) { return { name: name, visible: FIELDS[name].visible }; }) }, view: panelViewState() };
}
function setSignalSubset(names, override) {
  if (!override) configuredSignals = Array.isArray(names) ? names.slice() : null;
  signalSubset = Array.isArray(names) ? new Set(names) : null;
  signalSubsetOverride = !!override;
  setHiddenChannels(Object.keys(hiddenChannelNames), !!replaySession);
}
function restorePanelView(state) {
  if (!state || typeof state !== 'object' || Array.isArray(state)) throw new Error('Invalid waveform view');
  // Whitelist settings before using the legacy project deserializer.
  var allowed = {};
  ['channels', 'globalYView', 'bufferPoints', 'watchColumns', 'triggerSettings', 'splitChannel'].forEach(function(key) { if (state[key] !== undefined) allowed[key] = state[key]; });
  allowed.channels = (Array.isArray(allowed.channels) ? allowed.channels : []).slice(0, 256).map(function(ch) {
    var next = {};
    ['name', 'visible', 'color', 'format', 'precision', 'thresholds', 'yOffset', 'yZoom', 'yAutoRange', 'yMin', 'yMax'].forEach(function(key) { if (ch[key] !== undefined) next[key] = ch[key]; });
    return next;
  });
  viewerPreferences = Object.assign({}, viewerPreferences, allowed);
  panelSignalStyles = {}; panelStyleCache = Object.create(null);
  hiddenChannelNames = {}; channelYState = {};
  Object.keys(FIELDS).forEach(function(name) {
    Object.assign(FIELDS[name], { visible: (!CHANNEL_METADATA[name] || CHANNEL_METADATA[name].source !== 'struct') && (!signalSubset || signalSubset.has(name)), format: 'auto', precision: 2, thresholds: null, color: initialChannelColors[name] || FIELDS[name].color });
  });
  if (!deserializeState(allowed)) throw new Error('Could not restore waveform view');
  allowed.channels.forEach(function(ch) { if (ch.visible === false) hiddenChannelNames[ch.name] = true; else if (ch.visible === true) delete hiddenChannelNames[ch.name]; });
  if (state.signalStyles && typeof state.signalStyles === 'object' && !Array.isArray(state.signalStyles)) {
    var styles = {};
    var styleSchema = semanticActions.find(function(a) { return a.name === 'waveform.style'; }).args;
    Object.keys(state.signalStyles).slice(0, 256).forEach(function(name) {
      var settings = Object.assign({ name: name }, state.signalStyles[name]);
      validateSemanticValue(styleSchema, settings, 'signalStyles');
      if (settings.color !== undefined && !/^#[0-9a-fA-F]{6}$/.test(settings.color)) throw new Error('Invalid channel color');
      if (settings.formula && window.__mklinkCompileSignalFormula) window.__mklinkCompileSignalFormula(settings.formula);
      delete settings.name; styles[name] = settings;
    });
    panelSignalStyles = styles;
    panelStyleCache = Object.create(null);
  }
  if (state.plotLayout === null) localPlotLayout = null;
  if (state.plotLayout && Array.isArray(state.plotLayout.panes) && state.plotLayout.panes.length && state.plotLayout.panes.length <= 64) {
    localPlotLayout = JSON.parse(JSON.stringify(state.plotLayout));
  }
  if (watchWorkspace) { workspaceSignature = null; setWorkspace(sharedWorkspaceSnapshot || { version: 2, groups: [{ id: 'main', name: 'Main', height: 240 }], panes: [{ id: 'main', name: 'Main', height: 240 }], signals: {} }, true); }
  workspaceY = Object.create(null);
  if (state.plotY && typeof state.plotY === 'object') Object.keys(state.plotY).slice(0, 64).forEach(function(group) {
    var range = state.plotY[group];
    if (Number.isFinite(range.yMin) && Number.isFinite(range.yMax) && range.yMax > range.yMin) workspaceY[group] = { yMin: range.yMin, yMax: range.yMax };
  });
  if (state.signals === null || Array.isArray(state.signals)) setSignalSubset(state.signals, true);
  else setSignalSubset(configuredSignals, false);
  if (state.timeline) {
    if (Number.isFinite(state.timeline.span) && state.timeline.span > 0) superwatchTimelineSpan = state.timeline.span;
    if (Number.isFinite(state.timeline.zoom) && state.timeline.zoom > 0) timelineView.zoom = state.timeline.zoom;
    if (Number.isFinite(state.timeline.offset)) timelineView.offset = Math.max(0, Math.min(1, state.timeline.offset));
    if (Number.isFinite(state.timeline.lag)) superwatchTimelineLag = Math.max(0, state.timeline.lag);
  }
  if (typeof state.legend === 'boolean') setChartLegendVisible(state.legend);
  if (!CONFIG.workbenchCapture && Number.isFinite(state.intervalInput) && state.intervalInput >= SUPERWATCH_MIN_INTERVAL && state.intervalInput <= 60) {
    intervalInput.value = String(state.intervalInput);
    intervalDirty = true;
  }
  if (state.cursor) applyCursorSettings(state.cursor);
  if (!CONFIG.workbenchCapture && typeof state.paused === 'boolean') {
    // A saved layout contains no retained samples to freeze after an offline
    // reload. Report the effective state immediately instead of a transient pause.
    renderPaused = state.paused && (acquisitionState === 'running' || !!replaySession);
    if (acquisitionState === 'running') updateCollectionUI(renderPaused ? 'paused' : 'running');
  }
  drawChart(); drawMinimap(); requestBinaryVisibleRangeAfterTimelineChange();
  return readSemanticState();
}
function applyCursorSettings(args) {
  if (typeof args.enabled === 'boolean' && args.enabled !== cursorState.enabled) document.getElementById('btn-cursor-toggle').click();
  if (args.mode && args.mode !== cursorState.mode) document.getElementById('btn-cursor-mode').click();
  if (Number.isFinite(args.a)) cursorState.a = { t: args.a };
  if (Number.isFinite(args.b)) cursorState.b = { t: args.b };
}
async function executeSemanticAction(action, args, context) {
  args = args || {};
  validateSemanticAction(action, args);
  if (viewerAbortController.signal.aborted) throw new Error('Waveform panel is disposed');
  if (action.startsWith('superwatch.')) {
    if (replaySession && action !== 'superwatch.status') throw new Error('Return to live before controlling device acquisition');
    if (action === 'superwatch.start') {
      // Explicit shared start cannot silently become the local Resume shortcut.
      renderPaused = false;
      return await startCollection(context);
    }
    if (action === 'superwatch.stop') return await stopCollection(context);
    if (action === 'superwatch.interval') return await applyCollectionInterval(args.interval, context);
    var response = await fetch(API_CTRL + 'status');
    var status = await response.json();
    if (!response.ok) throw new Error(apiErrorMessage(status, response.status));
    syncDashboardStatus(status);
    return status;
  }
  if (action === 'waveform.pause') {
    if (replaySession) { replaySession.control(args.paused ? 'pause' : 'play'); return readSemanticState(); }
    renderPaused = args.paused;
    if (acquisitionState === 'running') updateCollectionUI(renderPaused ? 'paused' : 'running');
  } else if (action === 'waveform.channels') setSignalSubset(args.names, true);
  else if (action === 'waveform.channel') {
    var channel = FIELDS[args.name];
    ['color', 'format', 'precision'].forEach(function(key) { if (args[key] !== undefined) channel[key] = args[key]; });
    if (args.color !== undefined) { panelSignalStyles[args.name] = Object.assign({}, panelSignalStyles[args.name], { color: args.color }); delete panelStyleCache[args.name]; }
    if (args.visible !== undefined) setChannelVisible(args.name, args.visible);
  } else if (action === 'waveform.style') {
    var stylePatch = Object.assign({}, args); delete stylePatch.name;
    panelSignalStyles[args.name] = Object.assign({}, panelSignalStyles[args.name], stylePatch);
    delete panelStyleCache[args.name];
    if (args.color !== undefined) FIELDS[args.name].color = args.color;
    requestBinaryVisibleRangeAfterTimelineChange();
  } else if (action === 'waveform.plot') {
    if (args.command === 'add' || args.command === 'assign') dispatchWorkspaceEvent(new CustomEvent('mklink:replay-' + args.command, {detail: args}));
    else if (args.command === 'split') dispatchWorkspaceEvent(new CustomEvent('mklink:workspace-split', { detail: { path: args.name } }));
    else if (args.command === 'merge') dispatchWorkspaceEvent(new CustomEvent('mklink:workspace-merge', { detail: { group: args.group } }));
    else dispatchWorkspaceEvent(new CustomEvent('mklink:workspace-resize', { detail: watchWorkspace.panes.map(function(p) { return p.id === args.group ? Object.assign({}, p, { height: args.height }) : p; }) }));
  } else if (action === 'waveform.legend') setChartLegendVisible(args.visible);
  else if (action === 'waveform.column') {
    if (args.visible !== undefined) setWatchColumnVisible(args.key, args.visible);
    if (args.width !== undefined) setWatchColumnWidth(args.key, args.width);
  } else if (action === 'waveform.viewport') {
    if (args.reset) resetTimelineView();
    if (args.span !== undefined) { superwatchTimelineSpan = args.span; superwatchTimelineUserAdjusted = true; }
    if (args.offset !== undefined) timelineView.offset = args.offset;
    var full = getFullTimeRange(), span = superwatchTimelineSpan || (full.tMax - full.tMin) / timelineView.zoom;
    superwatchTimelineLag = Math.max(0, (full.tMax - full.tMin - span) * (1 - timelineView.offset));
    publishLiveViewport();
    requestBinaryVisibleRangeAfterTimelineChange();
  } else if (action === 'waveform.y') {
    var y = args.name ? ensureChannelYState(args.name) : globalYView;
    if (args.auto !== undefined) { y.autoRange = args.auto; if (args.auto) { y.zoom = 1; y.offset = 0; } }
    if (args.min !== undefined) { y.autoRange = false; y.manualMin = args.min; y.manualMax = args.max; }
    if (args.zoom !== undefined) y.zoom = args.zoom;
    if (args.offset !== undefined) y.offset = args.offset;
    if (!args.name && chartPanelLayout && chartPanelLayout.panes) {
      chartPanelLayout.panes.filter(function(p) { return !args.group || p.id === args.group; }).forEach(function(panel) {
        if (args.auto) resetPanelY(panel);
        else if (args.min !== undefined) setPanelYRange(panel, args.min, args.max);
        else {
          var range = getPanelYRange(panel), center = (range.yMin + range.yMax) / 2 + (args.offset || 0), span = (range.yMax - range.yMin) / (args.zoom || 1);
          setPanelYRange(panel, center - span / 2, center + span / 2);
        }
      });
    }
  } else if (action === 'waveform.buffer') {
    if (!setBufferCapacity(args.points)) throw new Error('Buffer resize could not start');
    if (binaryCapacityOperation) await binaryCapacityOperation;
    if (RING_BUFFER_CAPACITY !== args.points) throw new Error('Buffer resize failed');
  } else if (action === 'waveform.trigger') {
    var trigger = Object.assign({}, serializeState().triggerSettings, args);
    deserializeState({ channels: [], globalYView: serializeState().globalYView, triggerSettings: trigger });
    if (args.enabled !== undefined) triggerSettings.enabled = args.enabled;
    document.getElementById('trigger-enable-btn').classList.toggle('active', triggerSettings.enabled);
    if (triggerSettings.enabled) armTrigger(); else resetTrigger();
  } else if (action === 'waveform.trigger.control') {
    if (args.command === 'reset') { triggerSettings.enabled = false; resetTrigger(); }
    else if (args.command === 'arm') { triggerSettings.enabled = true; armTrigger(); }
    else { if (triggerSettings.state !== 'armed') throw new Error('Trigger must be armed'); forceTrigger(); }
    document.getElementById('trigger-enable-btn').classList.toggle('active', triggerSettings.enabled);
  } else if (action === 'waveform.cursor') applyCursorSettings(args);
  else if (action === 'waveform.threshold') FIELDS[args.name].thresholds = args.clear ? null : normalizeThresholds(args);
  else if (action === 'waveform.png') return await exportPNG();
  else if (action === 'waveform.inspect') {
    updateCursorReadout();
    var names = Object.keys(FIELDS), offset = args.offset || 0;
    return { total: names.length, offset: offset, range: getVisibleTimeRange(), cursor: cursorReadout.textContent, plots: (activeWorkspacePanes() || []).slice(0, 64), channels: names.slice(offset, offset + (args.limit || 32)).map(function(name) {
      var field = FIELDS[name], latest = field.ringBuf.latest(), visible = getBinaryEnvelopeChannelRange(name);
      var rawLatest = latest && Number.isFinite(latest.y) ? latest.y : null;
      var displayedLatest = rawLatest === null ? null : calculatedValue(name, rawLatest);
      return { name: name, visible: field.visible, color: getChannelColor(name), format: field.format, precision: field.precision, style: signalStyle(name), latest: Number.isFinite(displayedLatest) ? displayedLatest : null, rawLatest: rawLatest, visibleMin: visible && Number.isFinite(visible.min) ? visible.min : null, visibleMax: visible && Number.isFinite(visible.max) ? visible.max : null };
    }) };
  }
  _watchStructGen++; updateWatchTable(); updateChartLegend(); drawChart(); drawMinimap(); updateCursorReadout(); scheduleViewerPreferences();
  return readSemanticState();
}
binaryViewer.catalog = function() { return JSON.parse(JSON.stringify(semanticActions)); };
binaryViewer.read = readSemanticState;
binaryViewer.validate = validateSemanticAction;
binaryViewer.execute = executeSemanticAction;
binaryViewer.restore = async function(state) {
  restorePanelView(state);
  if (binaryCapacityOperation) await binaryCapacityOperation;
  if (state.bufferPoints !== undefined && RING_BUFFER_CAPACITY !== state.bufferPoints) throw new Error('Could not restore panel buffer capacity');
  return readSemanticState();
};
binaryViewer.setSignals = setSignalSubset;
if (root) {
  root.tabIndex = -1;
  addViewerGlobalListener(root, 'pointerdown', function(event) {
    var focusable = event.target.closest('input,select,textarea,button,[tabindex]');
    if (!focusable || focusable === root) root.focus({ preventScroll: true });
  });
}
// END VIEWER FACTORY — instrumentation may inspect the closure at this boundary.
return binaryViewer;
}
window.__mklinkCreateWaveformViewer = createWaveformViewer;
// A classic script runs once per panel. Keep the host and its controls local.
{
  const viewerContext = document.currentScript?.__mklinkContext;
  if (viewerContext) { if (!viewerContext.cancelled) createWaveformViewer(viewerContext.config, viewerContext.root); }
  else if (typeof CONFIG !== 'undefined') createWaveformViewer(CONFIG, null);
}
