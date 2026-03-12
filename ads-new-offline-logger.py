#!/usr/bin/env python3
"""ADS-B Heatmap Viewer — Fully Offline"""

import sys, json, math
from pathlib import Path

import pandas as pd
from PyQt5.QtWidgets import (
    QApplication, QMainWindow, QWidget, QVBoxLayout,
    QPushButton, QLabel, QFileDialog, QComboBox, QGroupBox,
    QStatusBar, QProgressBar, QMessageBox, QSplitter, QCheckBox,
    QDateEdit, QTimeEdit
)
from PyQt5.QtWebEngineWidgets import QWebEngineView, QWebEngineSettings, QWebEnginePage
from PyQt5.QtCore import Qt, QThread, QObject, pyqtSignal, QUrl, QDate, QTime
from PyQt5.QtGui import QFont

BASE_DIR  = Path(__file__).parent
TILES_DIR = BASE_DIR / "tiles"
TILES_DIR.mkdir(exist_ok=True)

# ── Leaflet finder ────────────────────────────────────────────────────────────
def find_lib(names):
    for folder in [BASE_DIR / "libs", BASE_DIR]:
        for name in names:
            p = folder / name
            if p.exists():
                return p.as_posix()
    return None

# ── CSV Worker ────────────────────────────────────────────────────────────────
LAT_NAMES = {'lat','latitude','lat_deg','latitude_deg','y','ylat','wgs84_lat','pos_lat','gps_lat'}
LON_NAMES = {'lon','lng','longitude','lon_deg','long','longitude_deg','x','xlon',
             'wgs84_lon','pos_lon','xlong','gps_lon'}

class CSVWorker(QObject):
    finished = pyqtSignal(object, str)
    error    = pyqtSignal(str)
    progress = pyqtSignal(int)

    def __init__(self, filepath):
        super().__init__()
        self.filepath = filepath

    def run(self):
        try:
            self.progress.emit(10)
            df = pd.read_csv(self.filepath, low_memory=False)
            self.progress.emit(40)
            cols_lower = {c.lower().strip(): c for c in df.columns}
            lat_col = next((cols_lower[k] for k in LAT_NAMES if k in cols_lower), None)
            lon_col = next((cols_lower[k] for k in LON_NAMES if k in cols_lower), None)
            if not lat_col or not lon_col:
                self.error.emit(f"Cannot auto-detect lat/lon.\nColumns found: {list(df.columns)}")
                return
            df = df.copy()
            df[lat_col] = pd.to_numeric(df[lat_col], errors='coerce')
            df[lon_col] = pd.to_numeric(df[lon_col], errors='coerce')
            df = df.dropna(subset=[lat_col, lon_col])
            df = df[df[lat_col].between(-90, 90) & df[lon_col].between(-180, 180)].copy()
            df = df.reset_index(drop=True)
            df.attrs['lat_col'] = lat_col
            df.attrs['lon_col'] = lon_col
            self.progress.emit(95)
            self.finished.emit(df, f"Loaded {len(df):,} positions  |  lat={lat_col}  lon={lon_col}")
        except Exception as e:
            self.error.emit(str(e))

# ── Map page (title trick for JS→Python) ─────────────────────────────────────
class MapPage(QWebEnginePage):
    aircraft_clicked = pyqtSignal(list)
    def __init__(self, parent=None):
        super().__init__(parent)
        self.titleChanged.connect(self._on_title)
    def _on_title(self, title):
        if title.startswith('INSPECT:'):
            try:
                indices = [int(x) for x in title[8:].split(',') if x.strip()]
                self.aircraft_clicked.emit(indices)
            except Exception:
                pass

# ── Safe JSON serialiser (removes NaN/Inf) ───────────────────────────────────
def safe_json(pts):
    """Serialise list of [lat,lon,w,idx] — replaces NaN/Inf with null-safe values."""
    clean = []
    for p in pts:
        la, lo = p[0], p[1]
        if math.isfinite(la) and math.isfinite(lo):
            clean.append([round(la, 6), round(lo, 6), 1, p[3]])
    return json.dumps(clean)

# ── Map HTML builder ──────────────────────────────────────────────────────────
def build_map_html(points_json, max_pts=100000, max_native_zoom=11, show_dots=False):
    tiles_path   = TILES_DIR.as_posix()
    leaflet_css  = find_lib(["leaflet.min.css",  "leaflet.css"])  or ""
    leaflet_js   = find_lib(["leaflet.min.js",   "leaflet.js"])   or ""
    leaflet_heat = find_lib(["leaflet-heat.min.js","leaflet.heat.min.js","leaflet-heat.js"]) or ""
    show_dots_js = "true" if show_dots else "false"

    return f"""<!DOCTYPE html>
<html><head><meta charset="utf-8"/>
<style>
*{{margin:0;padding:0;box-sizing:border-box}}
html,body,#map{{width:100%;height:100%;background:#0d1117}}
#hud{{position:absolute;top:12px;right:12px;z-index:9999;
  background:rgba(13,17,23,0.88);color:#58d68d;padding:9px 13px;border-radius:8px;
  font-family:'Courier New',monospace;font-size:11px;
  border:1px solid rgba(88,214,141,0.25);line-height:1.9;pointer-events:none}}
#popup{{display:none;position:absolute;z-index:10000;background:#0d1117;
  border:1px solid #30363d;border-radius:10px;width:340px;max-height:520px;
  box-shadow:0 8px 32px rgba(0,0,0,0.7);font-family:'Courier New',monospace;
  font-size:11px;color:#c9d1d9;overflow:hidden;flex-direction:column}}
#popup-header{{display:flex;align-items:center;justify-content:space-between;
  padding:10px 14px;background:#161b22;border-bottom:1px solid #30363d;flex-shrink:0}}
#popup-title{{color:#58d68d;font-weight:bold;font-size:12px}}
#popup-selector{{display:none;margin:8px 14px 0;background:#161b22;border:1px solid #30363d;
  border-radius:4px;color:#c9d1d9;padding:4px 8px;font-family:'Courier New',monospace;
  font-size:11px;width:calc(100% - 28px);flex-shrink:0}}
#popup-close{{background:none;border:none;color:#666;font-size:16px;cursor:pointer;padding:0 4px}}
#popup-close:hover{{color:#fff}}
#popup-body{{overflow-y:auto;padding:10px 14px;flex:1;
  scrollbar-width:thin;scrollbar-color:#30363d #0d1117}}
.pr{{display:flex;padding:3px 0;border-bottom:1px solid #1a1f26}}
.pr:last-child{{border-bottom:none}}
.pk{{color:#8b949e;min-width:140px;flex-shrink:0}}
.pv{{color:#e6edf3;word-break:break-all}}
.ps{{color:#58d68d;font-size:10px;letter-spacing:1px;padding:6px 0 3px;text-transform:uppercase}}
.leaflet-tile-pane{{filter:brightness(0.88) saturate(1.1)}}
</style>
<link rel="stylesheet" href="file://{leaflet_css}"/>
<script src="file://{leaflet_js}"></script>
<script src="file://{leaflet_heat}"></script>
</head><body>
<div id="map"></div>
<div id="hud">Loading…</div>
<div id="popup">
  <div id="popup-header">
    <span id="popup-title">✈ Aircraft Data</span>
    <button id="popup-close" onclick="closePopup()">✕</button>
  </div>
  <select id="popup-selector" onchange="showAC(this.value)"></select>
  <div id="popup-body"></div>
</div>
<script>
(function(){{
  if(typeof L==='undefined'){{
    document.getElementById('hud').textContent='ERROR: Leaflet not found — place leaflet.min.js + leaflet-heat.min.js in libs/ folder';
    return;
  }}

  const TILES    = "file://{tiles_path}/{{z}}/{{x}}/{{y}}.png";
  const ALL_PTS  = {points_json};
  const MAX      = {max_pts};
  const SHOW_DOTS= {show_dots_js};

  const map = L.map('map',{{center:[20,0],zoom:2,preferCanvas:true,attributionControl:false}});
  L.tileLayer(TILES,{{
    maxZoom:18, maxNativeZoom:{max_native_zoom}, tileSize:256,
    errorTileUrl:'data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAAC0lEQVQI12NgAAIABQAABjE+ibYAAAAASUVORK5CYII='
  }}).addTo(map);

  const pts = ALL_PTS.length > MAX
    ? ALL_PTS.filter((_,i)=>i % Math.ceil(ALL_PTS.length/MAX)===0)
    : ALL_PTS;

  // ── Heatmap ──────────────────────────────────────────────────────────────
  if(typeof L.heatLayer!=='undefined' && pts.length>0){{
    // Count points per 0.1-degree cell to calibrate the colour scale
    const bins={{}};
    for(let i=0;i<pts.length;i++){{
      const k=(Math.round(pts[i][0]*10)/10)+','+(Math.round(pts[i][1]*10)/10);
      bins[k]=(bins[k]||0)+1;
    }}
    const counts=Object.values(bins).sort((a,b)=>a-b);
    const n=counts.length;
    // Use 85th percentile so the top 15% of cells get the hot colours
    // This guarantees red appears wherever there's a real cluster
    const threshold = counts[Math.floor(n*0.85)] || 1;

    L.heatLayer(pts.map(p=>[p[0],p[1],1]),{{
      radius:22,
      blur:15,
      maxZoom:18,
      max:threshold,
      minOpacity:0.4,
      gradient:{{
        0.0:'#000080',
        0.3:'#0047ab',
        0.5:'#00bfff',
        0.65:'#00ff88',
        0.8:'#ffff00',
        0.92:'#ff6600',
        1.0:'#ff0000'
      }}
    }}).addTo(map);
  }}

  // ── Dot markers (optional) ───────────────────────────────────────────────
  if(SHOW_DOTS && pts.length>0){{
    const dotPts = pts.length>20000
      ? pts.filter((_,i)=>i%Math.ceil(pts.length/20000)===0)
      : pts;
    for(let i=0;i<dotPts.length;i++){{
      L.circleMarker([dotPts[i][0],dotPts[i][1]],{{
        radius:2,color:'#58d68d',weight:0,
        fillColor:'#58d68d',fillOpacity:0.7
      }}).addTo(map);
    }}
  }}

  // ── Auto-fit bounds (loop, safe for large arrays) ────────────────────────
  if(pts.length>0){{
    let minLa=pts[0][0],maxLa=pts[0][0],minLo=pts[0][1],maxLo=pts[0][1];
    for(let i=1;i<pts.length;i++){{
      if(pts[i][0]<minLa) minLa=pts[i][0];
      if(pts[i][0]>maxLa) maxLa=pts[i][0];
      if(pts[i][1]<minLo) minLo=pts[i][1];
      if(pts[i][1]>maxLo) maxLo=pts[i][1];
    }}
    map.fitBounds([[minLa,minLo],[maxLa,maxLo]],{{padding:[30,30]}});
  }}

  // ── Popup ─────────────────────────────────────────────────────────────────
  let ring=null, curRows={{}};

  function haversineM(lat1,lon1,lat2,lon2){{
    const R=6371000,dLat=(lat2-lat1)*Math.PI/180,dLon=(lon2-lon1)*Math.PI/180;
    const a=Math.sin(dLat/2)**2+Math.cos(lat1*Math.PI/180)*Math.cos(lat2*Math.PI/180)*Math.sin(dLon/2)**2;
    return R*2*Math.atan2(Math.sqrt(a),Math.sqrt(1-a));
  }}

  window.closePopup=function(){{
    document.getElementById('popup').style.display='none';
    if(ring){{map.removeLayer(ring);ring=null;}}
  }};
  window.showAC=function(key){{const r=curRows[key];if(r) renderRow(r);}};

  const PRIORITY=['icao24','icao','hex','callsign','flight','registration','tail',
    'origin_country','lat','latitude','lon','longitude','lng',
    'altitude','alt','baro_altitude','geo_altitude',
    'velocity','speed','heading','track','vertical_rate',
    'squawk','on_ground','time','timestamp','last_contact'];

  function renderRow(row){{
    const shown=new Set();
    let html='<div class="ps">Key Fields</div>';
    PRIORITY.forEach(k=>{{
      if(k in row){{
        html+=`<div class="pr"><span class="pk">${{k}}</span><span class="pv">${{row[k]}}</span></div>`;
        shown.add(k);
      }}
    }});
    const rest=Object.entries(row).filter(([k])=>!shown.has(k));
    if(rest.length){{
      html+='<div class="ps" style="margin-top:6px">All Fields</div>';
      rest.forEach(([k,v])=>{{html+=`<div class="pr"><span class="pk">${{k}}</span><span class="pv">${{v}}</span></div>`;}});
    }}
    document.getElementById('popup-body').innerHTML=html;
  }}

  map.on('click',function(e){{
    const clat=e.latlng.lat,clon=e.latlng.lng;
    const mpp=40075016.686*Math.cos(clat*Math.PI/180)/Math.pow(2,map.getZoom()+8);
    const searchR=mpp*45;
    const nearby=[];
    for(let i=0;i<ALL_PTS.length;i++){{
      if(haversineM(clat,clon,ALL_PTS[i][0],ALL_PTS[i][1])<searchR){{
        nearby.push(ALL_PTS[i]);
        if(nearby.length>=100) break;
      }}
    }}
    if(ring){{map.removeLayer(ring);ring=null;}}
    if(nearby.length===0){{document.getElementById('popup').style.display='none';return;}}
    ring=L.circleMarker([clat,clon],{{radius:12,color:'#fff',weight:2,fill:false,dashArray:'5,3'}}).addTo(map);
    const cp=map.latLngToContainerPoint(e.latlng);
    const mw=map.getContainer().offsetWidth,mh=map.getContainer().offsetHeight;
    let px=cp.x+20,py=cp.y-20;
    if(px+355>mw) px=cp.x-355;
    if(py+540>mh) py=mh-545;
    if(py<10) py=10;
    const pop=document.getElementById('popup');
    pop.style.left=px+'px';pop.style.top=py+'px';pop.style.display='flex';
    document.getElementById('popup-title').textContent='✈ Loading…';
    document.getElementById('popup-body').innerHTML='';
    document.getElementById('popup-selector').style.display='none';
    document.title='INSPECT:'+nearby.map(p=>p[3]).join(',');
  }});

  window.populatePopup=function(rowsJson){{
    const rows=JSON.parse(rowsJson);
    if(!rows||!rows.length) return;
    curRows={{}};
    const ID=['icao24','icao','hex','callsign','flight','tail','registration'];
    let idCol=null;
    for(const c of ID){{if(c in rows[0]){{idCol=c;break;}}}}
    rows.forEach((r,i)=>{{
      const key=idCol?String(r[idCol]||'?').trim():String(i);
      if(!(key in curRows)) curRows[key]=r;
    }});
    const keys=Object.keys(curRows);
    document.getElementById('popup-title').textContent='✈ '+(keys.length>1?keys.length+' nearby':keys[0]||'Aircraft');
    const sel=document.getElementById('popup-selector');
    if(keys.length>1){{
      sel.innerHTML=keys.map(k=>`<option value="${{k}}">✈ ${{k}}</option>`).join('');
      sel.style.display='block';
    }} else sel.style.display='none';
    renderRow(curRows[keys[0]]);
  }};-

  function updateHud(){{
    document.getElementById('hud').innerHTML=
      '&#128225; '+pts.length.toLocaleString()+' pts'+
      (ALL_PTS.length>MAX?' <small style="color:#555">(sampled)</small>':'')+
      '<br>&#128301; zoom '+map.getZoom()+
      '<br>&#128205; '+map.getCenter().lat.toFixed(3)+', '+map.getCenter().lng.toFixed(3);
  }}
  map.on('moveend zoomend',updateHud);
  updateHud();
}})();
</script></body></html>"""


# ── Stylesheet ────────────────────────────────────────────────────────────────
DARK = """
QMainWindow,QWidget{background:#0d1117;color:#c9d1d9;font-family:'Segoe UI',sans-serif;font-size:12px}
QGroupBox{border:1px solid #30363d;border-radius:6px;margin-top:8px;padding-top:8px}
QGroupBox::title{subcontrol-origin:margin;left:10px;color:#58d68d}
QPushButton{background:#21262d;color:#c9d1d9;border:1px solid #30363d;border-radius:5px;padding:5px 10px}
QPushButton:hover{background:#1f6feb;color:#fff;border-color:#1f6feb}
QPushButton:disabled{background:#161b22;color:#444}
QSpinBox,QDoubleSpinBox,QComboBox,QDateEdit,QTimeEdit{background:#161b22;border:1px solid #30363d;border-radius:4px;color:#c9d1d9;padding:3px 6px}
QComboBox::drop-down,QDateEdit::drop-down,QTimeEdit::drop-down{border:none}
QComboBox QAbstractItemView{background:#161b22;color:#c9d1d9;selection-background-color:#1f6feb}
QProgressBar{background:#161b22;border:1px solid #30363d;border-radius:4px;text-align:center}
QProgressBar::chunk{background:#1f6feb;border-radius:3px}
QStatusBar{background:#161b22;color:#8b949e;border-top:1px solid #30363d}
QLabel{color:#c9d1d9}
QCheckBox{color:#c9d1d9}
QScrollBar:vertical{background:#0d1117;width:8px}
QScrollBar::handle:vertical{background:#30363d;border-radius:4px}
"""


# ── Main Window ───────────────────────────────────────────────────────────────
class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.df          = None
        self.csv_thread  = None
        self._csv_worker = None
        self._time_col   = None
        self._init_ui()

    def _init_ui(self):
        self.setWindowTitle("ADS-B Heatmap Viewer  ·  Offline Satellite")
        self.resize(1400, 900)
        self.setStyleSheet(DARK)

        splitter = QSplitter(Qt.Horizontal)
        self.setCentralWidget(splitter)

        # ── Left panel ────────────────────────────────────────────────────
        left = QWidget()
        left.setFixedWidth(270)
        lv = QVBoxLayout(left)
        lv.setContentsMargins(8,8,8,8)
        lv.setSpacing(8)

        # File
        g_file = QGroupBox("CSV File")
        gfl = QVBoxLayout(g_file)
        btn_open = QPushButton("📂  Open CSV…")
        btn_open.setMinimumHeight(34)
        btn_open.clicked.connect(self.open_csv)
        self.file_lbl = QLabel("No file loaded")
        self.file_lbl.setStyleSheet("color:#555;font-size:11px")
        self.file_lbl.setWordWrap(True)
        gfl.addWidget(btn_open)
        gfl.addWidget(self.file_lbl)
        lv.addWidget(g_file)

        # Filters
        g_filt = QGroupBox("Filters")
        gfl2 = QVBoxLayout(g_filt)

        gfl2.addWidget(QLabel("ICAO24 / Aircraft:"))
        self.icao_combo = QComboBox()
        self.icao_combo.addItem("— All aircraft —", None)
        self.icao_combo.setMaxVisibleItems(20)
        self.icao_combo.setEnabled(False)
        gfl2.addWidget(self.icao_combo)

        gfl2.addWidget(QLabel("Altitude band:"))
        self.alt_combo = QComboBox()
        self.alt_combo.addItems([
            "— All altitudes —",
            "Ground / Low      (0 – 3,000 ft)",
            "Approach          (3,000 – 10,000 ft)",
            "Climb / Descent   (10,000 – 25,000 ft)",
            "Cruise            (25,000 – 40,000 ft)",
            "High              (40,000 ft +)",
        ])
        gfl2.addWidget(self.alt_combo)

        # Date filter
        self.date_cb = QCheckBox("Filter by date")
        self.date_cb.toggled.connect(lambda v: self.date_widget.setVisible(v))
        gfl2.addWidget(self.date_cb)
        self.date_widget = QWidget()
        dfl = QVBoxLayout(self.date_widget)
        dfl.setContentsMargins(0,0,0,0); dfl.setSpacing(4)
        dfl.addWidget(QLabel("From:"))
        self.date_from = QDateEdit(); self.date_from.setCalendarPopup(True)
        self.date_from.setDate(QDate.currentDate().addDays(-7))
        self.date_from.setDisplayFormat("yyyy-MM-dd")
        dfl.addWidget(self.date_from)
        dfl.addWidget(QLabel("To:"))
        self.date_to = QDateEdit(); self.date_to.setCalendarPopup(True)
        self.date_to.setDate(QDate.currentDate())
        self.date_to.setDisplayFormat("yyyy-MM-dd")
        dfl.addWidget(self.date_to)
        self.date_widget.setVisible(False)
        gfl2.addWidget(self.date_widget)

        # Time filter
        self.time_cb = QCheckBox("Filter by time of day")
        self.time_cb.toggled.connect(lambda v: self.time_widget.setVisible(v))
        gfl2.addWidget(self.time_cb)
        self.time_widget = QWidget()
        tfl = QVBoxLayout(self.time_widget)
        tfl.setContentsMargins(0,0,0,0); tfl.setSpacing(4)
        tfl.addWidget(QLabel("From:"))
        self.time_from = QTimeEdit(); self.time_from.setTime(QTime(0,0))
        self.time_from.setDisplayFormat("HH:mm")
        tfl.addWidget(self.time_from)
        tfl.addWidget(QLabel("To:"))
        self.time_to = QTimeEdit(); self.time_to.setTime(QTime(23,59))
        self.time_to.setDisplayFormat("HH:mm")
        tfl.addWidget(self.time_to)
        self.time_widget.setVisible(False)
        gfl2.addWidget(self.time_widget)

        btn_cf = QPushButton("✖  Clear Filters")
        btn_cf.clicked.connect(self._clear_filters)
        gfl2.addWidget(btn_cf)
        lv.addWidget(g_filt)

        # Display options
        g_disp = QGroupBox("Display")
        gdl = QVBoxLayout(g_disp)
        self.dots_cb = QCheckBox("Show flight path dots")
        self.dots_cb.setToolTip("Draw a dot at every recorded position (re-render to apply)")
        gdl.addWidget(self.dots_cb)
        lv.addWidget(g_disp)

        self.data_prog = QProgressBar()
        self.data_prog.setVisible(False)
        lv.addWidget(self.data_prog)

        btn_r = QPushButton("🗺️  Render Heatmap")
        btn_r.setMinimumHeight(38)
        btn_r.clicked.connect(self.render_map)
        lv.addWidget(btn_r)

        btn_e = QPushButton("💾  Export HTML")
        btn_e.clicked.connect(self.export_html)
        lv.addWidget(btn_e)

        lv.addStretch()
        splitter.addWidget(left)

        # ── Map ───────────────────────────────────────────────────────────
        self.map_page = MapPage()
        self.map_page.aircraft_clicked.connect(self._on_map_click)
        self.map_view = QWebEngineView()
        self.map_view.setPage(self.map_page)
        s = self.map_view.settings()
        s.setAttribute(QWebEngineSettings.LocalContentCanAccessFileUrls, True)
        s.setAttribute(QWebEngineSettings.LocalContentCanAccessRemoteUrls, True)
        s.setAttribute(QWebEngineSettings.JavascriptEnabled, True)
        self.map_view.setHtml(self._splash())
        splitter.addWidget(self.map_view)
        splitter.setSizes([270, 1130])

        self.sb = QStatusBar()
        self.setStatusBar(self.sb)
        self.sb.showMessage("Ready — open a CSV to begin")

    # ── CSV ───────────────────────────────────────────────────────────────────
    def open_csv(self):
        path, _ = QFileDialog.getOpenFileName(
            self, "Open ADS-B CSV", "", "CSV Files (*.csv *.tsv *.txt);;All Files (*)")
        if not path: return
        self.file_lbl.setText(Path(path).name)
        self.data_prog.setVisible(True); self.data_prog.setValue(0)
        self.sb.showMessage(f"Loading {Path(path).name}…")
        worker = CSVWorker(path)
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.finished.connect(self._csv_done)
        worker.error.connect(self._csv_error)
        worker.progress.connect(self.data_prog.setValue)
        worker.finished.connect(thread.quit)
        thread.finished.connect(thread.deleteLater)
        self.csv_thread = thread; self._csv_worker = worker
        thread.start()

    def _csv_done(self, df, msg):
        self.df = df
        self.data_prog.setVisible(False)
        self.sb.showMessage(msg)
        self._populate_icao(df)
        self._detect_time_col(df)
        self.render_map()

    def _csv_error(self, msg):
        self.data_prog.setVisible(False)
        QMessageBox.critical(self, "CSV Error", msg)
        self.sb.showMessage("Error loading CSV")

    def _detect_time_col(self, df):
        self._time_col = None
        TIME_NAMES = ('time','timestamp','datetime','date_time','last_contact','time_utc','date','recorded_at')
        for col in df.columns:
            if col.lower().strip() in TIME_NAMES:
                try:
                    parsed = pd.to_datetime(df[col], errors='coerce')
                    if parsed.notna().sum() > len(df) * 0.5:
                        self.df.loc[:, col] = parsed
                        self._time_col = col
                        mn, mx = parsed.min(), parsed.max()
                        if pd.notna(mn):
                            self.date_from.setDate(QDate(mn.year, mn.month, mn.day))
                            self.date_to.setDate(QDate(mx.year, mx.month, mx.day))
                        break
                except Exception:
                    pass

    def _populate_icao(self, df):
        self.icao_combo.blockSignals(True)
        self.icao_combo.clear()
        self.icao_combo.addItem("— All aircraft —", None)
        col = next((c for c in df.columns if c.lower() in ('icao24','icao','hex')), None)
        if col:
            for v in sorted(df[col].dropna().astype(str).str.strip().unique()):
                if v: self.icao_combo.addItem(f"✈  {v}", v)
            self.icao_combo.setEnabled(True)
        self.icao_combo.blockSignals(False)

    def _clear_filters(self):
        self.icao_combo.setCurrentIndex(0)
        self.alt_combo.setCurrentIndex(0)
        self.date_cb.setChecked(False)
        self.time_cb.setChecked(False)

    # ── Filters ───────────────────────────────────────────────────────────────
    def _apply_filters(self, df):
        lat = df.attrs['lat_col']
        lon = df.attrs['lon_col']

        # ICAO
        icao_val = self.icao_combo.currentData()
        if icao_val:
            col = next((c for c in df.columns if c.lower() in ('icao24','icao','hex')), None)
            if col:
                df = df[df[col].astype(str).str.strip() == icao_val].copy()

        # Altitude
        ALT_BANDS = [None,(0,3000),(3000,10000),(10000,25000),(25000,40000),(40000,99999)]
        band = ALT_BANDS[self.alt_combo.currentIndex()]
        if band:
            col = next((c for c in df.columns if 'alt' in c.lower()), None)
            if col:
                df = df.copy()
                df.loc[:, col] = pd.to_numeric(df[col], errors='coerce')
                df = df[df[col].between(band[0], band[1])]

        # Date
        if self.date_cb.isChecked() and self._time_col and self._time_col in df.columns:
            qf = self.date_from.date(); qt = self.date_to.date()
            dt_from = pd.Timestamp(qf.year(), qf.month(), qf.day())
            dt_to   = pd.Timestamp(qt.year(), qt.month(), qt.day()) + pd.Timedelta(days=1)
            tc = pd.to_datetime(df[self._time_col], errors='coerce')
            df = df[tc.between(dt_from, dt_to)]

        # Time of day
        if self.time_cb.isChecked() and self._time_col and self._time_col in df.columns:
            qf = self.time_from.time(); qt = self.time_to.time()
            t_from = pd.Timestamp(f"2000-01-01 {qf.hour():02d}:{qf.minute():02d}").time()
            t_to   = pd.Timestamp(f"2000-01-01 {qt.hour():02d}:{qt.minute():02d}").time()
            tc = pd.to_datetime(df[self._time_col], errors='coerce')
            df = df[tc.dt.time.between(t_from, t_to)]

        df.attrs['lat_col'] = lat
        df.attrs['lon_col'] = lon
        return df

    # ── Render ────────────────────────────────────────────────────────────────
    def render_map(self):
        if self.df is None:
            self.sb.showMessage("Load a CSV first."); return
        df  = self._apply_filters(self.df.copy())
        lat = df.attrs['lat_col']
        lon = df.attrs['lon_col']
        if len(df) == 0:
            self.sb.showMessage("No points after filtering."); return

        # Build points list — skip NaN/Inf
        pts = []
        for i, row in df[[lat, lon]].iterrows():
            la, lo = float(row[lat]), float(row[lon])
            if math.isfinite(la) and math.isfinite(lo):
                pts.append([la, lo, 1, int(i)])

        html = build_map_html(
            json.dumps(pts),
            max_pts=100000,
            show_dots=self.dots_cb.isChecked()
        )
        self.map_view.setHtml(html, QUrl.fromLocalFile(str(BASE_DIR) + "/"))
        self.sb.showMessage(f"Rendered {len(pts):,} points")

    def export_html(self):
        if self.df is None: return
        path, _ = QFileDialog.getSaveFileName(self, "Export HTML", "adsb_map.html", "HTML (*.html)")
        if not path: return
        df  = self._apply_filters(self.df.copy())
        lat = df.attrs['lat_col']; lon = df.attrs['lon_col']
        pts = []
        for i, row in df[[lat, lon]].iterrows():
            la, lo = float(row[lat]), float(row[lon])
            if math.isfinite(la) and math.isfinite(lo):
                pts.append([la, lo, 1, int(i)])
        Path(path).write_text(
            build_map_html(json.dumps(pts), max_pts=200000, show_dots=self.dots_cb.isChecked()),
            encoding='utf-8'
        )
        self.sb.showMessage(f"Saved → {path}")

    # ── Map click ─────────────────────────────────────────────────────────────
    def _on_map_click(self, indices):
        if self.df is None: return
        valid = [i for i in indices if 0 <= i < len(self.df)]
        if not valid: return
        rows = [self.df.iloc[i].to_dict() for i in valid]
        rows_json = json.dumps(rows, default=str)
        escaped = rows_json.replace('\\','\\\\').replace("'","\\'")
        self.map_view.page().runJavaScript(f"window.populatePopup('{escaped}')")

    def _splash(self):
        return """<!DOCTYPE html><html>
        <body style="margin:0;background:#0d1117;display:flex;align-items:center;
        justify-content:center;height:100vh;font-family:'Courier New',monospace;
        color:#58d68d;text-align:center">
        <div>
          <div style="font-size:52px;margin-bottom:16px">📡</div>
          <div style="font-size:18px;letter-spacing:3px;font-weight:bold">ADS-B HEATMAP VIEWER</div>
          <div style="color:#333;margin-top:10px">Open a CSV to begin</div>
        </div></body></html>"""


if __name__ == "__main__":
    app = QApplication(sys.argv)
    app.setFont(QFont("Segoe UI", 10))
    win = MainWindow()
    win.show()
    sys.exit(app.exec_())
