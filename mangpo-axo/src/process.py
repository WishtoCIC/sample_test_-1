"""Overture raw JSON -> local-metre model meshes for the axonometric viewer."""
import json, math, random, base64, struct, statistics, sys
import numpy as np
import shapely
from shapely.geometry import shape, Polygon, MultiPolygon, LineString, MultiLineString, Point, box
from shapely.ops import unary_union, substring
from shapely import affinity
import mapbox_earcut as earcut

random.seed(7)
D = json.load(open('data/raw.json'))
LAT0, LON0 = 37.2457, 127.0570          # 망포역 (영통로 x 덕영대로)
KX = 111320 * math.cos(math.radians(LAT0)); KY = 110574
HALF_W, HALF_H = 250.0, 175.0

def proj_coords(c):
    return [((x - LON0) * KX, (y - LAT0) * KY) for x, y, *_ in c]

def proj_geom(g):
    if g['type'] == 'Polygon':
        return Polygon(proj_coords(g['coordinates'][0]), [proj_coords(r) for r in g['coordinates'][1:]])
    if g['type'] == 'MultiPolygon':
        return MultiPolygon([Polygon(proj_coords(p[0]), [proj_coords(r) for r in p[1:]]) for p in g['coordinates']])
    if g['type'] == 'LineString':
        return LineString(proj_coords(g['coordinates']))
    raise ValueError(g['type'])

# ---------------------------------------------------------------- main-road orientation
segs = []
for t in D['t']:
    t['geo'] = proj_geom(t['geometry'])
    t['nm'] = (t['names'] or {}).get('primary')
S = 0.0; C = 0.0
for t in D['t']:
    if t['class'] not in ('trunk', 'primary', 'secondary', 'tertiary'): continue
    g = t['geo'].intersection(Point(0, 0).buffer(260))
    for ls in getattr(g, 'geoms', [g]):
        if ls.is_empty or ls.geom_type != 'LineString': continue
        c = list(ls.coords)
        for (x0, y0), (x1, y1) in zip(c, c[1:]):
            L = math.hypot(x1 - x0, y1 - y0); a = math.atan2(y1 - y0, x1 - x0)
            S += L * math.sin(4 * a); C += L * math.cos(4 * a)
theta = math.atan2(S, C) / 4                      # dominant grid angle (mod 90)
# pick the representative closest to 덕영대로 (east-west) so it runs along x
ROT = -theta
print('grid angle deg', math.degrees(theta), file=sys.stderr)
def rot(g): return affinity.rotate(g, ROT, origin=(0, 0), use_radians=True)
CLIP = box(-HALF_W, -HALF_H, HALF_W, HALF_H)

# ---------------------------------------------------------------- buildings
B = []
for b in D['b']:
    g = rot(proj_geom(b['geometry'])).buffer(0)
    if not g.intersects(CLIP): continue
    full_area = g.area
    gc = g.intersection(CLIP)
    if gc.area < 6: continue
    B.append(dict(id=b['id'], geo=gc, full=g, area=full_area, h=b['height'], f=b['num_floors'],
                  cls=b['class'], name=(b['names'] or {}).get('primary'),
                  src=b['sources'][0]['dataset'], cut=gc.area < full_area - 0.5))

def floor_h(cls):
    return {'apartments': 2.9, 'commercial': 3.8, 'office': 3.9, 'retail': 4.2, 'school': 3.6,
            'church': 4.5, 'public': 3.8}.get(cls, 3.1)

known = [b for b in B if b['h'] or b['f']]
for b in known:
    if b['f'] is None: b['f'] = max(1, round(b['h'] / floor_h(b['cls'])))
    if b['h'] is None: b['h'] = b['f'] * floor_h(b['cls']) + 1.0
    b['est'] = False; b['basis'] = 'Overture/OSM 기록'

def area_prior(A, cls):
    if cls == 'apartments': return 15
    if A < 30: return 1
    if A < 90: return 2
    if A < 180: return 3
    if A < 330: return 4
    if A < 700: return 5
    if A < 1500: return 7
    return 9

for b in B:
    if 'est' in b: continue
    c = b['full'].representative_point()
    nb = []
    for k in known:
        d = c.distance(k['full'].representative_point())
        r = k['area'] / b['area']
        if d < 110 and 0.4 < r < 2.5:
            nb.append((d, k['f'], k['h'] / k['f']))
    prior = area_prior(b['area'], b['cls'])
    if len(nb) >= 2 and b['area'] > 250:
        nb.sort(); nb = nb[:6]
        med = statistics.median([f for _, f, _ in nb])
        f = round(0.75 * med + 0.25 * prior)
        basis = f'주변 유사 규모 {len(nb)}동 중앙값 {med:g}층 + 면적'
    else:
        # small footprint: blend with any nearby known low-rise as tiebreak only
        f = prior; basis = f'면적 {b["area"]:.0f}㎡ 기준'
    b['f'] = max(1, int(f)); b['h'] = b['f'] * floor_h(b['cls']) + (0.6 if b['f'] > 1 else 0.3)
    b['est'] = True; b['basis'] = basis
print('buildings', len(B), 'estimated', sum(b['est'] for b in B), file=sys.stderr)

# ---------------------------------------------------------------- transport
def frac_parts(line, rules, flag):
    """return list of (start,end) fractions where flag applies"""
    out = []
    for r in rules or []:
        if flag in (r.get('values') or []):
            bt = r.get('between') or [0, 1]
            out.append(tuple(bt))
    return out

def ground_part(t):
    """geometry minus tunnel parts (in projected, unrotated coords)"""
    g = t['geo']; L = g.length
    tun = frac_parts(g, t.get('road_flags'), 'is_tunnel') + frac_parts(g, t.get('rail_flags'), 'is_tunnel')
    for r in t.get('level_rules') or []:
        if r['value'] < 0: tun.append(tuple(r.get('between') or [0, 1]))
    if not tun: return [g], []
    tun.sort(); keep = []; under = []; pos = 0.0
    for a, b_ in tun:
        if a > pos: keep.append(substring(g, pos * L, a * L))
        under.append(substring(g, a * L, b_ * L)); pos = max(pos, b_)
    if pos < 1: keep.append(substring(g, pos * L, L))
    return [k for k in keep if k.length > 0.5], under

LANES = {'trunk': 6, 'primary': 6, 'secondary': 6, 'tertiary': 4, 'unclassified': 2, 'residential': 2,
         'living_street': 1, 'service': 1}
SIDEW = {'trunk': 4.5, 'primary': 4.5, 'secondary': 4.5, 'tertiary': 3.5, 'unclassified': 2.0,
         'residential': 1.6, 'living_street': 0, 'service': 0}
LW = 3.25
roads = []; rails_under = []; foot = []; xings = []
for t in D['t']:
    oneway = any(a.get('when') and a['when'].get('heading') for a in (t.get('access_restrictions') or []))
    keep, under = ground_part(t)
    if t['subtype'] == 'rail':
        for u in under + keep:
            g = rot(u).intersection(CLIP)
            if not g.is_empty: rails_under.append((g, t['nm']))
        continue
    cls = t['class']
    if cls in ('footway', 'path', 'cycleway', 'steps', 'pedestrian'):
        for k in keep:
            g = rot(k).intersection(CLIP.buffer(5))
            if g.is_empty: continue
            if t.get('subclass') == 'crosswalk': xings.append(g)
            else: foot.append(g)
        continue
    if cls not in LANES: continue
    n = LANES[cls]
    if t['nm'] == '덕영대로': n = 8
    if t.get('subclass') == 'link': n = 2
    if oneway: n = max(1, n // 2) if t.get('subclass') != 'link' else 1
    if cls == 'service' and t.get('subclass') in ('parking_aisle', 'driveway'): n = 1
    w = n * LW + (0.0 if cls == 'service' else 0.5)
    if cls == 'service': w = 4.0
    for k in keep:
        g = rot(k).intersection(CLIP.buffer(40))
        for ls in getattr(g, 'geoms', [g]):
            if ls.is_empty or ls.geom_type != 'LineString' or ls.length < 0.5: continue
            roads.append(dict(g=ls, cls=cls, n=n, w=w, sw=SIDEW[cls] if t.get('subclass') != 'link' else 0,
                              ow=oneway, nm=t['nm']))

carr = unary_union([r['g'].buffer(r['w'] / 2, cap_style='flat' if r['cls'] != 'service' else 'round', join_style='round', quad_segs=6) for r in roads])
carr = unary_union([carr] + [r['g'].buffer(r['w'] / 2, quad_segs=8) for r in roads if r['cls'] != 'service'])  # round joins at nodes
walk = unary_union([r['g'].buffer(r['w'] / 2 + r['sw'], quad_segs=8) for r in roads if r['sw'] > 0] +
                   [f.buffer(1.1, quad_segs=3) for f in foot])
bfoot = unary_union([b['geo'] for b in B])
walk = walk.difference(carr).difference(bfoot.buffer(0.2))
carr = carr.intersection(CLIP).buffer(0)
walk = walk.intersection(CLIP).buffer(0)
walk = shapely.simplify(walk, 0.05)

# ---------------------------------------------------------------- junction detection
from collections import defaultdict
ends = defaultdict(list)
for i, r in enumerate(roads):
    c = list(r['g'].coords)
    for p, q in ((c[0], c[1]), (c[-1], c[-2])):
        key = (round(p[0] / 1.5), round(p[1] / 1.5))
        ends[key].append((i, p, q))
# merge nearby keys (dual carriageways meet close by): cluster ends within 22 m
pts = [(k, v) for k, v in ends.items()]
junctions = []
used = set()
allends = [(e[1], e) for v in ends.values() for e in v]
for k, v in ends.items():
    if len(v) >= 3 or (len(v) >= 2 and max(roads[e[0]]['w'] for e in v) > 9 and len({roads[e[0]]['nm'] for e in v}) > 1):
        junctions.append((v[0][1], v))
jpts = [Point(p) for p, _ in junctions]
# junction zones: no lane markings inside
jzone = unary_union([Point(p).buffer(max(roads[e[0]]['w'] for e in v) * 0.5 + 1.5) for p, v in junctions]) if junctions else Polygon()

# ---------------------------------------------------------------- markings
marks_white = []; marks_yellow = []
def dash(ls, on, off, phase=0.0):
    L = ls.length; out = []; s = phase
    while s < L:
        e = min(L, s + on)
        if e - s > 0.2: out.append(substring(ls, s, e))
        s += on + off
    return out
def strip(ls, w): return ls.buffer(w / 2, cap_style='flat', join_style='mitre')
for r in roads:
    if r['cls'] == 'service' or r['n'] < 2 and not r['ow']: continue
    g = r['g']; n = r['n']
    if r['ow']:
        # yellow median edge on the left, white dashed lane dividers
        left = g.offset_curve(r['w'] / 2 - 0.45)
        if not left.is_empty: marks_yellow.append(strip(left, 0.15))
        for k in range(1, n):
            o = r['w'] / 2 - k * LW
            ln = g.offset_curve(o)
            for ls in getattr(ln, 'geoms', [ln]):
                if ls.is_empty: continue
                for d in dash(ls, 3.0, 5.0): marks_white.append(strip(d, 0.15))
    else:
        if n >= 4:
            for o in (-0.18, 0.18):
                ln = g.offset_curve(o)
                if not ln.is_empty: marks_yellow.append(strip(ln, 0.15))
        else:
            for d in dash(g, 3.0, 3.0): marks_yellow.append(strip(d, 0.15))
        half = n // 2
        for k in range(1, half):
            for sgn in (-1, 1):
                ln = g.offset_curve(sgn * k * LW)
                for ls in getattr(ln, 'geoms', [ln]):
                    if ls.is_empty: continue
                    for d in dash(ls, 3.0, 5.0): marks_white.append(strip(d, 0.15))
mw = unary_union(marks_white).difference(jzone).intersection(carr.buffer(-0.3)) if marks_white else Polygon()
my = unary_union(marks_yellow).difference(jzone).intersection(carr.buffer(-0.3)) if marks_yellow else Polygon()

# crosswalks: OSM crossings + auto at junction arms
def zebra(cross_line, road_w_dir_len=4.0):
    """cross_line: LineString across carriageway. stripes parallel to road."""
    c = list(cross_line.coords); (x0, y0), (x1, y1) = c[0], c[-1]
    L = math.hypot(x1 - x0, y1 - y0)
    if L < 2: return []
    ux, uy = (x1 - x0) / L, (y1 - y0) / L; nx, ny = -uy, ux
    out = []; s = 0.5
    while s < L - 0.4:
        cx, cy = x0 + ux * s, y0 + uy * s
        hw = 0.25; hl = road_w_dir_len / 2
        out.append(Polygon([(cx - ux * hw - nx * hl, cy - uy * hw - ny * hl), (cx + ux * hw - nx * hl, cy + uy * hw - ny * hl),
                            (cx + ux * hw + nx * hl, cy + uy * hw + ny * hl), (cx - ux * hw + nx * hl, cy - uy * hw + ny * hl)]))
        s += 1.0
    return out
zeb = []
xing_lines = []
for x in xings:
    for ls in getattr(x, 'geoms', [x]):
        if ls.geom_type != 'LineString': continue
        seg = ls.intersection(carr)
        for s in getattr(seg, 'geoms', [seg]):
            if s.geom_type == 'LineString' and s.length > 3:
                c = list(s.coords); xing_lines.append(LineString([c[0], c[-1]]))
for p, v in junctions:
    wmax = max(roads[e[0]]['w'] for e in v)
    if wmax < 6: continue
    for (i, a, b_) in v:
        r = roads[i]
        if r['w'] < 6 or r['cls'] in ('service',): continue
        g = r['g']
        # walk distance from junction end
        d0 = wmax / 2 + 3.5 + r['sw'] * 0.3
        if g.length < d0 + 6: continue
        at_start = Point(g.coords[0]).distance(Point(a)) < 0.01
        pt = g.interpolate(d0 if at_start else g.length - d0)
        pt2 = g.interpolate((d0 + 1) if at_start else g.length - d0 - 1)
        dx, dy = pt2.x - pt.x, pt2.y - pt.y; L = math.hypot(dx, dy) or 1
        nx, ny = -dy / L, dx / L; hw = r['w'] / 2
        cl = LineString([(pt.x - nx * hw, pt.y - ny * hw), (pt.x + nx * hw, pt.y + ny * hw)])
        if any(cl.distance(o) < 14 for o in xing_lines): continue
        if not CLIP.buffer(-3).contains(pt): continue
        xing_lines.append(cl)
zebra_polys = []
for cl in xing_lines:
    zebra_polys += zebra(cl, 4.0)
zw = unary_union(zebra_polys).intersection(carr.buffer(-0.25)) if zebra_polys else Polygon()
# stop lines 1.5 m before each crossing on approaching half
mw = mw.difference(unary_union([c.buffer(4.5, cap_style='flat') for c in xing_lines]) if xing_lines else Polygon())
my = my.difference(unary_union([c.buffer(2.4, cap_style='flat') for c in xing_lines]) if xing_lines else Polygon())

# ---------------------------------------------------------------- mesh builder
# vertex: x y z  mat layer id  u v len fh   (10 floats)
V = []; I = []
def tri_poly(poly, z, mat, layer, oid, flip=False):
    if poly.is_empty or poly.area < 0.01: return
    poly = shapely.orient_polygons(poly) if hasattr(shapely, 'orient_polygons') else poly
    rings = [list(poly.exterior.coords)[:-1]] + [list(r.coords)[:-1] for r in poly.interiors]
    verts = np.array([p for r in rings for p in r], dtype=np.float64)
    if len(verts) < 3: return
    idx = np.cumsum([len(r) for r in rings]).astype(np.uint32)
    tris = earcut.triangulate_float64(verts, idx)
    base = len(V)
    for x, y in verts: V.append((x, y, z, mat, layer, oid, 0, 0, 0, 0))
    for k in range(0, len(tris), 3):
        a, b_, c = tris[k], tris[k + 1], tris[k + 2]
        (ax, ay), (bx, by), (cx, cy) = verts[a], verts[b_], verts[c]
        ccw = (bx - ax) * (cy - ay) - (by - ay) * (cx - ax) > 0
        if ccw != (not flip): b_, c = c, b_
        I.extend((base + a, base + b_, base + c))
def on_edge(x, y): return abs(abs(x) - HALF_W) < 0.05 or abs(abs(y) - HALF_H) < 0.05
def walls(poly, z0, z1, mat, layer, oid, fh=0.0, ring_filter=None):
    rings = [poly.exterior] + list(poly.interiors)
    for ri, ring in enumerate(rings):
        c = list(ring.coords)
        # exterior must be ccw, holes cw so that outward normal = right of travel? we use (dy,-dx) outward for ccw
        if ring.is_ccw != (ri == 0): c = c[::-1]
        for (x0, y0), (x1, y1) in zip(c, c[1:]):
            L = math.hypot(x1 - x0, y1 - y0)
            if L < 0.05: continue
            m_ = mat
            if mat == 6 and on_edge(x0, y0) and on_edge(x1, y1): m_ = 15
            b0 = len(V)
            V.append((x0, y0, z0, m_, layer, oid, 0, 0, L, fh)); V.append((x1, y1, z0, m_, layer, oid, L, 0, L, fh))
            V.append((x1, y1, z1, m_, layer, oid, L, z1 - z0, L, fh)); V.append((x0, y0, z1, m_, layer, oid, 0, z1 - z0, L, fh))
            I.extend((b0, b0 + 1, b0 + 2, b0, b0 + 2, b0 + 3))
def polys(g):
    if g.is_empty: return []
    if g.geom_type == 'Polygon': return [g]
    return [p for p in getattr(g, 'geoms', []) if p.geom_type == 'Polygon']
def prism(poly, z0, z1, mat, layer, oid, fh=0.0, topmat=None):
    for p in polys(poly):
        walls(p, z0, z1, mat, layer, oid, fh)
        tri_poly(p, z1, topmat if topmat is not None else mat, layer, oid)
def boxp(cx, cy, w, d, ang):
    return affinity.rotate(box(cx - w / 2, cy - d / 2, cx + w / 2, cy + d / 2), ang, origin=(cx, cy), use_radians=True)

M = dict(ground=0, section=1, road=2, walk=3, white=4, yellow=5, wall=6, roof=7, parapet=8, ptop=9,
         pent=10, tank=11, ac=12, zebra=13, curb=14)
# layers: 0 plate, 1 street, 2 building, 3 roof equipment
ID_GROUND, ID_ROAD, ID_WALK, ID_PLATE = 1, 2, 3, 4
# ground plate
PL = CLIP
tri_poly(PL, 0.0, M['ground'], 0, ID_GROUND)
walls(PL, -8.0, 0.0, M['section'], 0, ID_PLATE)
# street layer
for p in polys(carr): tri_poly(p, 0.02, M['road'], 1, ID_ROAD)
for p in polys(walk): prism(p, 0.0, 0.15, M['curb'], 1, ID_WALK, topmat=M['walk'])
for p in polys(mw): tri_poly(p, 0.05, M['white'], 1, ID_ROAD)
for p in polys(my): tri_poly(p, 0.05, M['yellow'], 1, ID_ROAD)
for p in polys(zw): tri_poly(p, 0.05, M['zebra'], 1, ID_ROAD)

# buildings + roofs
equip = {'pent': 0, 'tank': 0, 'ac': 0}
out_b = []
for k, b in enumerate(B):
    oid = 10 + k * 4
    g = shapely.simplify(b['geo'], 0.15)
    h = b['h']; fh = floor_h(b['cls'])
    prism(g, 0.0, h, M['wall'], 2, oid, fh=fh, topmat=M['roof'])
    for p in polys(g):
        A = p.area
        if A < 25: continue
        inner = p.buffer(-0.3, join_style='mitre')
        ring = p.difference(inner)
        par_h = 1.1 if b['f'] >= 3 else 0.8
        for rp in polys(ring):
            walls(rp, h, h + par_h, M['parapet'], 3, oid + 1)
            tri_poly(rp, h + par_h, M['ptop'], 3, oid + 1)
        if A < 45: continue
        safe = p.buffer(-1.4, join_style='mitre')
        if safe.is_empty: continue
        mrr = p.minimum_rotated_rectangle
        cc = list(mrr.exterior.coords)
        e1 = (cc[1][0] - cc[0][0], cc[1][1] - cc[0][1]); e2 = (cc[2][0] - cc[1][0], cc[2][1] - cc[1][1])
        if math.hypot(*e1) < math.hypot(*e2): e1, e2 = e2, e1
        ang = math.atan2(e1[1], e1[0]); Llong = math.hypot(*e1)
        cen = p.centroid
        occupied = []
        # stair penthouses (one per ~ core)
        ncore = 1 if b['f'] < 8 else max(1, min(6, round(Llong / 22)))
        pw, pd, ph = (5.5, 4.0, 3.2) if b['f'] >= 6 else (3.4, 2.8, 2.8)
        placed_pent = []
        for ci in range(ncore):
            s = (ci + 0.5) / ncore - 0.5
            cx = cen.x + math.cos(ang) * s * Llong * 0.92; cy = cen.y + math.sin(ang) * s * Llong * 0.92
            for shrink in (1.0, 0.75):
                bp = boxp(cx, cy, pw * shrink, pd * shrink, ang)
                if safe.contains(bp): break
            else:
                continue
            prism(bp, h, h + ph, M['pent'], 3, oid + 2, topmat=M['ptop'])
            walls(bp.buffer(-0.0001), h + ph, h + ph + 0.4, M['parapet'], 3, oid + 2) if False else None
            occupied.append(bp.buffer(0.6)); placed_pent.append((bp, cx, cy)); equip['pent'] += 1
        # water tank: on penthouse roof for tall, on roof for low
        if placed_pent and (b['f'] >= 3):
            bp, cx, cy = placed_pent[0]
            r = 1.05 if b['f'] < 6 else 1.5
            tank = Point(cx, cy).buffer(r, quad_segs=3)
            base_z = h + ph
            prism(tank, base_z, base_z + (1.6 if b['f'] < 6 else 2.2), M['tank'], 3, oid + 3, topmat=M['tank'])
            equip['tank'] += 1
        elif A > 60:
            for _ in range(10):
                tx = random.uniform(*safe.bounds[0::2]); ty = random.uniform(*safe.bounds[1::2])
                tank = Point(tx, ty).buffer(1.0, quad_segs=3)
                if safe.contains(tank.buffer(0.3)) and not any(o.intersects(tank) for o in occupied):
                    prism(tank, h, h + 1.5, M['tank'], 3, oid + 3); occupied.append(tank.buffer(0.5)); equip['tank'] += 1; break
        # outdoor AC units: rows along long axis, more on commercial / low-rise
        n_ac = int(min(14, A / (60 if b['cls'] in ('commercial', 'office', 'retail', None) else 140)))
        if b['f'] >= 15: n_ac = min(n_ac, 3)
        tries = 0; done = 0
        while done < n_ac and tries < 80:
            tries += 1
            tx = random.uniform(*safe.bounds[0::2]); ty = random.uniform(*safe.bounds[1::2])
            # snap a short row of 1-3 units
            k_units = random.choice((1, 2, 2, 3))
            row = [boxp(tx + math.cos(ang) * j * 1.05, ty + math.sin(ang) * j * 1.05, 0.9, 0.38, ang) for j in range(k_units)]
            un = unary_union(row)
            if safe.contains(un) and not any(o.intersects(un) for o in occupied):
                for u in row: prism(u, h, h + 0.75, M['ac'], 3, oid + 3)
                occupied.append(un.buffer(0.7)); done += k_units; equip['ac'] += k_units
    c = b['geo'].representative_point()
    out_b.append(dict(i=k, oid=oid, id=b['id'], name=b['name'], cls=b['cls'], f=b['f'], h=round(b['h'], 1),
                      a=round(b['area']), est=b['est'], basis=b['basis'], src=b['src'],
                      c=(round(c.x, 1), round(c.y, 1)), cut=b['cut']))
print('equip', equip, 'verts', len(V), 'tris', len(I) // 3, file=sys.stderr)

# hidden lines: outline of underground rail / road tunnel corridors, dashed
def hidden_outline(geoms, half, on, off):
    if not geoms: return []
    u = unary_union([g.buffer(half, cap_style='flat', join_style='round') for g in geoms]).intersection(CLIP.buffer(-0.5))
    out = []
    for p_ in polys(u):
        for ring in [p_.exterior] + list(p_.interiors):
            ls = LineString(ring.coords)
            # drop parts that run along the clip boundary
            for d in dash(ls, on, off):
                if all(abs(abs(x) - HALF_W) > 1 and abs(abs(y) - HALF_H) > 1 for x, y in d.coords):
                    out.append([[round(x, 2), round(y, 2)] for x, y in d.coords])
    return out
rail_geoms = [g for g, nm in rails_under for g in getattr(g, 'geoms', [g]) if g.geom_type == 'LineString']
hid = hidden_outline(rail_geoms, 5.5, 4.0, 2.5)
tun_geoms = []
for t in D['t']:
    if t['subtype'] != 'road': continue
    _, under = ground_part(t)
    for u in under:
        g = rot(u).intersection(CLIP)
        tun_geoms += [l for l in getattr(g, 'geoms', [g]) if not l.is_empty and l.geom_type == 'LineString']
tun_lines = hidden_outline(tun_geoms, 4.5, 2.0, 2.0)

# labels
labels = []
def longest_piece(name):
    best = None
    for r in roads:
        if r['nm'] != name: continue
        g = r['g'].intersection(CLIP.buffer(-20))
        for ls in getattr(g, 'geoms', [g]):
            if ls.geom_type == 'LineString' and (best is None or ls.length > best.length): best = ls
    return best
for nm in ('덕영대로', '영통로', '신원로', '영통로200번길', '덕영대로1555번길'):
    ls = longest_piece(nm)
    if ls is None: continue
    p = ls.interpolate(0.5, normalized=True); q = ls.interpolate(min(ls.length, ls.length * 0.5 + 3))
    labels.append(dict(t=nm, x=round(p.x, 1), y=round(p.y, 1), z=0.3, a=round(math.atan2(q.y - p.y, q.x - p.x), 3), k='road'))
# station label at underground rail closest to origin
bestp = None
for g, nm in rails_under:
    if nm != '분당선': continue
    p = shapely.ops.nearest_points(g, Point(0, 0))[0]
    if bestp is None or p.distance(Point(0, 0)) < bestp.distance(Point(0, 0)): bestp = p
if bestp is not None:
    labels.append(dict(t='망포역 · 수인분당선 (지하)', x=round(bestp.x, 1), y=round(bestp.y, 1), z=0.3, a=0, k='sta'))

# north vector in model coordinates
north = (math.cos(ROT + math.pi / 2), math.sin(ROT + math.pi / 2))
Va = np.array(V, dtype=np.float32); Ia = np.array(I, dtype=np.uint32)
out = dict(
    meta=dict(lat=LAT0, lon=LON0, rot=ROT, north=north, hw=HALF_W, hh=HALF_H, release='2026-11-18.0',
              nb=len(B), nest=sum(b['est'] for b in B), equip=equip,
              nroad=len(roads), nxing=len(xing_lines)),
    v=base64.b64encode(Va.tobytes()).decode(), i=base64.b64encode(Ia.tobytes()).decode(),
    b=out_b, hid=hid, tun=tun_lines, labels=labels)
json.dump(out, open('data/model.json', 'w'), ensure_ascii=False, separators=(',', ':'))
print('size MB', len(json.dumps(out)) / 1e6, file=sys.stderr)
