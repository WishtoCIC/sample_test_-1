import pyarrow.fs as fs, pyarrow.parquet as pq, pyarrow as pa, os, json, sys
from concurrent.futures import ThreadPoolExecutor
s=fs.S3FileSystem(anonymous=True,region='us-west-2',proxy_options=os.environ['HTTPS_PROXY'])
R='overturemaps-us-west-2/release/2026-11-18.0/'
lat0,lon0=37.2456,127.0571
dlat=430/111000; dlon=430/88620
X0,X1,Y0,Y1=lon0-dlon,lon0+dlon,lat0-dlat,lat0+dlat
def rg_hits(path):
    f=pq.ParquetFile(path,filesystem=s); md=f.metadata
    names=[md.schema.column(i).path for i in range(md.num_columns)]
    ix={n:names.index('bbox.'+n) for n in ['xmin','xmax','ymin','ymax']}
    hits=[]
    for r in range(md.num_row_groups):
        g=md.row_group(r); st={k:g.column(i).statistics for k,i in ix.items()}
        if st['xmin'].min<X1 and st['xmax'].max>X0 and st['ymin'].min<Y1 and st['ymax'].max>Y0: hits.append(r)
    return path,hits
def fetch(theme,typ,cols):
    fi=s.get_file_info(fs.FileSelector(R+f'theme={theme}/type={typ}/'))
    with ThreadPoolExecutor(32) as ex: res=list(ex.map(rg_hits,[x.path for x in fi]))
    res=[r for r in res if r[1]]; print(typ,[(p[-60:],h) for p,h in res],file=sys.stderr)
    out=[]
    for p,h in res:
        f=pq.ParquetFile(p,filesystem=s)
        for r in h:
            t=f.read_row_group(r,columns=cols+['bbox']).to_pylist()
            out+= [x for x in t if x['bbox']['xmin']<X1 and x['bbox']['xmax']>X0 and x['bbox']['ymin']<Y1 and x['bbox']['ymax']>Y0]
    return out
import shapely
b=json.load(open('data/raw.json'))['b']
t=fetch('transportation','segment',['id','geometry','subtype','class','names','road_flags','subclass','rail_flags','level_rules','width_rules','road_surface','access_restrictions'])
for x in t: x['geometry']=shapely.from_wkb(x['geometry']).__geo_interface__; x.pop('bbox')
json.dump({'b':b,'t':t},open('data/raw.json','w'),default=str)
print(len(b),len(t))
