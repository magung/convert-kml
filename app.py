import os
import uuid
import zipfile
import io
from flask import Flask, render_template, request, send_file, after_this_request
import ezdxf
from fastkml import kml
from shapely.geometry import Point, LineString, mapping
from pyproj import Transformer

app = Flask(__name__)

# CONFIG: Ubah EPSG:32748 sesuai zona lokasi Anda (UTM 48S = Jakarta/Jawa)
TO_CAD_TRANSFORMER = Transformer.from_crs("epsg:4326", "epsg:32748", always_xy=True)
TO_KML_TRANSFORMER = Transformer.from_crs("epsg:32748", "epsg:4326", always_xy=True)

def get_features(node):
    f = getattr(node, "features", [])
    return f() if callable(f) else f


@app.route('/')
def index():
    return render_template('index.html')

# --- KONVERSI KE DXF (Support KML & KMZ) ---
@app.route('/convert-to-dxf', methods=['POST'])
def to_dxf():
    if 'file' not in request.files:
        return "File tidak ditemukan", 400
    
    file = request.files['file']
    filename_orig = file.filename.lower()
    output_filename = f"out_{uuid.uuid4().hex}.dxf"
    
    try:
        # Handle KMZ atau KML
        if filename_orig.endswith('.kmz'):
            with zipfile.ZipFile(file) as z:
                kml_names = [n for n in z.namelist() if n.endswith('.kml')]
                kml_content = z.read(kml_names[0])
        else:
            kml_content = file.read()

        k = kml.KML()
        k.from_string(kml_content.decode('utf-8'))
        
        doc = ezdxf.new('R2010')
        msp = doc.modelspace()
        
        # Ekstraksi Geometri Sederhana
        for feature in get_features(k):
            if hasattr(feature, 'features'):
                for placemark in get_features(feature):
                    if hasattr(placemark, 'geometry'):
                        geom = placemark.geometry
                        if isinstance(geom, LineString):
                            coords = [TO_CAD_TRANSFORMER.transform(x, y) for x, y in geom.coords]
                            msp.add_lwpolyline(coords)
                        elif isinstance(geom, Point):
                            x, y = TO_CAD_TRANSFORMER.transform(geom.x, geom.y)
                            msp.add_point((x, y))

        doc.saveas(output_filename)

        @after_this_request
        def remove_file(response):
            if os.path.exists(output_filename): os.remove(output_filename)
            return response

        return send_file(output_filename, as_attachment=True, download_name="converted.dxf")

    except Exception as e:
        return f"Error: {str(e)}", 500

# --- KONVERSI KE KML ---
@app.route('/convert-to-kml', methods=['POST'])
def to_kml():
    if 'file' not in request.files:
        return "File tidak ditemukan", 400
    
    file = request.files['file']
    temp_dxf = f"temp_{uuid.uuid4().hex}.dxf"
    output_kml = f"out_{uuid.uuid4().hex}.kml"
    file.save(temp_dxf)
    
    try:
        doc = ezdxf.readfile(temp_dxf)
        msp = doc.modelspace()
        
        k = kml.KML()
        ns = '{http://www.opengis.net/kml/2.2}'
        d = kml.Document(ns=ns, id='1', name='CAD Export')
        k.append(d)
        
        for entity in msp:
            if entity.dxftype() == 'LWPOLYLINE':
                coords = [TO_KML_TRANSFORMER.transform(p[0], p[1]) for p in entity.get_points()]
                p_mark = kml.Placemark(ns=ns, id=uuid.uuid4().hex, name='Line')
                p_mark.geometry = LineString(coords)
                d.append(p_mark)
            elif entity.dxftype() == 'POINT':
                x, y, _ = entity.dxf.location
                lon, lat = TO_KML_TRANSFORMER.transform(x, y)
                p_mark = kml.Placemark(ns=ns, id=uuid.uuid4().hex, name='Point')
                p_mark.geometry = Point(lon, lat)
                d.append(p_mark)

        with open(output_kml, "w", encoding='utf-8') as f_out:
            f_out.write(k.to_string(prettyprint=True))

        @after_this_request
        def remove_temp(response):
            for f in [temp_dxf, output_kml]:
                if os.path.exists(f): os.remove(f)
            return response

        return send_file(output_kml, as_attachment=True, download_name="converted.kml")

    except Exception as e:
        return f"Error: {str(e)}", 500

# --- PREVIEW DATA ON MAP ---
@app.route('/preview', methods=['POST'])
def preview():
    if 'file' not in request.files:
        return {"error": "File tidak ditemukan"}, 400
    
    file = request.files['file']
    filename_orig = file.filename.lower()
    features = []
    
    try:
        if filename_orig.endswith('.kmz') or filename_orig.endswith('.kml'):
            if filename_orig.endswith('.kmz'):
                with zipfile.ZipFile(file) as z:
                    kml_names = [n for n in z.namelist() if n.endswith('.kml')]
                    kml_content = z.read(kml_names[0])
            else:
                kml_content = file.read()

            import xml.etree.ElementTree as ET
            # Gunakan ElementTree untuk melompati masalah namespace/struktur fastkml dan ambil semua geometri
            tree = ET.fromstring(kml_content)
            for elem in tree.iter():
                if '}' in elem.tag:
                    elem.tag = elem.tag.split('}', 1)[1]
            
            for placemark in tree.findall('.//Placemark'):
                # Point
                pt = placemark.find('.//Point/coordinates')
                if pt is not None and pt.text:
                    coords = pt.text.strip().split(',')
                    if len(coords) >= 2:
                        try:
                            features.append({
                                'type': 'Feature',
                                'geometry': {
                                    'type': 'Point',
                                    'coordinates': [float(coords[0]), float(coords[1])]
                                }
                            })
                        except: pass
                
                # LineString
                ls = placemark.find('.//LineString/coordinates')
                if ls is not None and ls.text:
                    coords_list = []
                    for c in ls.text.strip().split():
                        parts = c.split(',')
                        if len(parts) >= 2:
                            try: coords_list.append([float(parts[0]), float(parts[1])])
                            except: pass
                    if coords_list:
                        features.append({
                            'type': 'Feature',
                            'geometry': {
                                'type': 'LineString',
                                'coordinates': coords_list
                            }
                        })
                
                # Polygon
                poly = placemark.find('.//Polygon//coordinates')
                if poly is not None and poly.text:
                    coords_list = []
                    for c in poly.text.strip().split():
                        parts = c.split(',')
                        if len(parts) >= 2:
                            try: coords_list.append([float(parts[0]), float(parts[1])])
                            except: pass
                    if coords_list:
                        features.append({
                            'type': 'Feature',
                            'geometry': {
                                'type': 'Polygon',
                                'coordinates': [coords_list]
                            }
                        })
        
        elif filename_orig.endswith('.dxf'):
            temp_dxf = f"temp_preview_{uuid.uuid4().hex}.dxf"
            file.save(temp_dxf)
            doc = ezdxf.readfile(temp_dxf)
            msp = doc.modelspace()
            
            for entity in msp:
                if entity.dxftype() == 'LWPOLYLINE':
                    coords = [TO_KML_TRANSFORMER.transform(p[0], p[1]) for p in entity.get_points()]
                    features.append({
                        'type': 'Feature',
                        'geometry': {
                            'type': 'LineString',
                            'coordinates': coords
                        }
                    })
                elif entity.dxftype() == 'POINT':
                    x, y, _ = entity.dxf.location
                    lon, lat = TO_KML_TRANSFORMER.transform(x, y)
                    features.append({
                        'type': 'Feature',
                        'geometry': {
                            'type': 'Point',
                            'coordinates': [lon, lat]
                        }
                    })
            if os.path.exists(temp_dxf):
                os.remove(temp_dxf)
        else:
            return {"error": "Format tidak didukung"}, 400

        return {"type": "FeatureCollection", "features": features}

    except Exception as e:
        import traceback
        traceback.print_exc()
        return {"error": str(e)}, 500

if __name__ == '__main__':
    # Saat di PythonAnywhere, bagian ini tidak tereksekusi (di-handle oleh WSGI)
    app.run(debug=True, port=5000)