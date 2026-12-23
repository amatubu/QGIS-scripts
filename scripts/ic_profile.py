# SPDX-FileCopyrightText: 2026 Naoki IIMURA
# SPDX-License-Identifier: GPL-3.0-or-later

# 必要なモジュールのインポート
import heapq
from collections import Counter, defaultdict
import numpy as np
from qgis.PyQt.QtCore import QCoreApplication
from qgis.core import (
    Qgis,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterRasterLayer,
    QgsProcessingParameterNumber,
    QgsProcessingParameterFeatureSink,
    QgsFeature,
    QgsFeatureSink,
    QgsGeometry,
    QgsPoint,
    QgsPointXY,
    QgsWkbTypes,
)

# 線の端がこの距離(m)より近ければ、つながっているとみなす
SNAP = 2.0
# 高速道路との分岐点からこの距離(m)より近い交差は、分岐のための並走とみなして立体交差にしない
JUNCTION_MARGIN = 40.0
# 線の端からこの距離(m)より近い交差は、接続とみなして立体交差にしない
END_MARGIN = 3.0
# 高速道路と隣り合うところで、高さの上限を置く間隔(m)
SIDE_STEP = 10.0


# クラス定義 (プロセシングフレームワークを継承)
class IcProfileAlgorithm(QgsProcessingAlgorithm):
    # パラメータに使用するID
    LINES = 'LINES'
    BUFFER = 'BUFFER'
    CLIP = 'CLIP'
    HIGHWAY_LINES = 'HIGHWAY_LINES'
    HIGHWAY = 'HIGHWAY'
    ROADS = 'ROADS'
    DEM = 'DEM'
    THICKNESS = 'THICKNESS'
    ROAD_THICKNESS = 'ROAD_THICKNESS'
    OUTPUT = 'OUTPUT'

    # 多言語対応
    def tr(self, string):
        return QCoreApplication.translate('Processing', string)

    # インスタンス生成
    def createInstance(self):
        return IcProfileAlgorithm()

    # モジュール名(ユニークID)の定義
    def name(self):
        return 'icprofile'

    # ツールボックスに表示される名称の定義
    def displayName(self):
        return self.tr('ICのランプに高さをつけるツール (IC Profile)')

    # ツールが属するグループの名称
    def group(self):
        return self.tr('Custom Polygon Tools')

    # ツールが属するグループのID
    def groupId(self):
        return 'custompolygontools'

    # ツールの説明(ツール実行時、右側に表示されるヘルプ)
    def shortHelpString(self):
        return self.tr(
            '<b>【概要】</b><br>'
            'IC のランプの中心線を拡幅し、高速道路から一般道へ下りていく高さ(Z)をつけたポリゴンを出力します。<br><br>'
            '<b>【処理】</b><br>'
            'ランプの中心線の端と交差で高さを決め、そのあいだを一定の勾配でつなぎます。<br>'
            '・高速道路の中心線につながる端は、高速道路と同じ高さ<br>'
            '・行き止まりの端(一般道につながる端)は、上面が一般道の上面(地面+道路の厚み)<br>'
            '・ほかのランプの途中につながる端は、そこで合流する<br>'
            '・高速道路と隣り合うところは、上面を高速道路の上面より高くしない<br>'
            '・高速道路の中心線と交わるところは高速道路の下をくぐり、上面を高速道路の底(上面より IC の厚みだけ低い高さ)まで下げる<br>'
            '・一般道の中心線と交わるところは一般道の上を越え、上面を一般道の上面より道路の厚みだけ高くする<br>'
            '・高速道路から行き止まりの端へ進む向きに、一度下げた高さには戻らない<br>'
            '中心線の地物ごとに別のポリゴンにし、各頂点にはその中心線のいちばん近い位置の高さを与えます。'
            'ランプの横断方向は水平になり、並んで走るランプは重なったまま、それぞれの高さになります。'
            '高速道路のポリゴンと重なる部分と、切り抜き範囲の端に残った道路幅の正方形より小さい切れ端は除きます。<br><br>'
            '<b>【留意事項】</b><br>'
            '出力の高さはランプの底(上面 − ICの厚み)です。厚みは Blender で上に押し出してつけ、底面は地形まで下ろします。'
            '高速道路のポリゴンは「道路の縦断をなだらかにするツール」の出力を使います。'
            '入力はすべて同じ座標系にしておいてください。'
        )

    # ツールの概要(ツールチップとして表示される)
    def shortDescription(self):
        return self.tr('ICのランプに、高速道路から一般道へ下りていく高さをつけます')

    # ツール実行画面の初期化(入力、出力パラメータの指定)
    def initAlgorithm(self, config=None):
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.LINES,
                self.tr('ランプの中心線'),
                [QgsProcessing.TypeVectorLine]
            )
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.BUFFER,
                self.tr('拡幅(片側) (m)'),
                type=QgsProcessingParameterNumber.Double,
                minValue=0.0
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.CLIP,
                self.tr('切り抜く範囲'),
                [QgsProcessing.TypeVectorPolygon]
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.HIGHWAY_LINES,
                self.tr('高速道路の中心線'),
                [QgsProcessing.TypeVectorLine]
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.HIGHWAY,
                self.tr('高さつきの高速道路ポリゴン'),
                [QgsProcessing.TypeVectorPolygon]
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.ROADS,
                self.tr('一般道の中心線'),
                [QgsProcessing.TypeVectorLine],
                optional=True
            )
        )
        self.addParameter(
            QgsProcessingParameterRasterLayer(
                self.DEM,
                self.tr('DEM')
            )
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.THICKNESS,
                self.tr('ICの厚み (m)'),
                type=QgsProcessingParameterNumber.Double,
                minValue=0.0
            )
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.ROAD_THICKNESS,
                self.tr('一般道の厚み (m)'),
                type=QgsProcessingParameterNumber.Double,
                minValue=0.0
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSink(
                self.OUTPUT,
                self.tr('高さつきのランプのポリゴン'),
                QgsProcessing.TypeVectorPolygon
            )
        )

    # 処理アルゴリズムの定義
    def processAlgorithm(self, parameters, context, feedback):
        # パラメータの取得
        lines = self.parameterAsSource(parameters, self.LINES, context)
        buffer = self.parameterAsDouble(parameters, self.BUFFER, context)
        clip = self.parameterAsSource(parameters, self.CLIP, context)
        highway_lines = self.parameterAsSource(parameters, self.HIGHWAY_LINES, context)
        highway = self.parameterAsSource(parameters, self.HIGHWAY, context)
        roads = self.parameterAsSource(parameters, self.ROADS, context)
        dem = self.parameterAsRasterLayer(parameters, self.DEM, context)
        thickness = self.parameterAsDouble(parameters, self.THICKNESS, context)
        road_thickness = self.parameterAsDouble(parameters, self.ROAD_THICKNESS, context)

        provider = dem.dataProvider()
        step = dem.rasterUnitsPerPixelX()

        def ground(p):
            value, ok = provider.sample(p, 1)
            if not ok:
                raise QgsProcessingException(f'ランプの点 ({p.x():.0f}, {p.y():.0f}) が DEM の範囲にありません。')
            return value

        # 高速道路の高さは、いちばん近い高速道路ポリゴンの頂点の高さ
        highway_line = QgsGeometry.unaryUnion([f.geometry() for f in highway_lines.getFeatures()])
        #   vertices() は元のジオメトリを参照するので、ジオメトリを変数に残してからたどる
        highway_geoms = [f.geometry() for f in highway.getFeatures()]
        highway_z = [(v.x(), v.y(), v.z()) for g in highway_geoms for v in g.vertices()]

        def highway_height(p):
            return min(highway_z, key=lambda t: (t[0] - p.x()) ** 2 + (t[1] - p.y()) ** 2)[2]

        def near_highway(p):
            return QgsGeometry.fromPointXY(p).distance(highway_line) < SNAP

        # ランプの網: 点(端・合流点・交差)と、点どうしを結ぶ線 [線, 始点, 終点, 中心線の地物]
        points = []

        def node(p):
            for i, q in enumerate(points):
                if p.distance(q) < 0.5:
                    return i
            points.append(p)
            return len(points) - 1

        features = list(lines.getFeatures())
        segments = []
        for k, feature in enumerate(features):
            for part in feature.geometry().asGeometryCollection():
                vertices = part.asPolyline()
                segments.append([part, node(vertices[0]), node(vertices[-1]), k])
        # 地物どうしのつなぎ目と、高速道路につながる端(あとで円を足して、角の欠けや高速道路とのすき間をふさぐ)
        joints = defaultdict(set)
        for _, a, b, k in segments:
            joints[a].add(k)
            joints[b].add(k)
        joints = {n: ks for n, ks in joints.items() if len(ks) > 1 or near_highway(points[n])}
        if not segments:
            raise QgsProcessingException('ランプの中心線がありません。')

        # 線を途中の点 n で 2 つに分ける
        def split(segment, t, n):
            g, a, b, k = segment
            segments.remove(segment)
            segments.append([QgsGeometry(g.constGet().curveSubstring(0, t)), a, n, k])
            segments.append([QgsGeometry(g.constGet().curveSubstring(t, g.length())), n, b, k])

        # ほかのランプの途中につながる端は、そのランプをそこで分けて合流点にする
        degree = Counter(n for s in segments for n in s[1:3])
        for i in [n for n, d in degree.items() if d == 1]:
            p = QgsGeometry.fromPointXY(points[i])
            if near_highway(points[i]):
                continue
            near = [s for s in segments if i not in s[1:3] and s[0].distance(p) < SNAP]
            if near:
                segment = min(near, key=lambda s: s[0].distance(p))
                split(segment, segment[0].lineLocatePoint(p), i)

        # 高速道路・一般道と交差するところで線を分け、くぐる・越える高さの制限をつける(高さはランプの底)
        junctions = [QgsGeometry.fromPointXY(p) for p in points if near_highway(p)]
        others = [(highway_line, 'under')]
        if roads is not None:
            others += [(f.geometry(), 'over') for f in roads.getFeatures()]
        crossings = []
        for g, _, _, _ in segments:
            for other, kind in others:
                intersection = g.intersection(other)
                for v in intersection.vertices():
                    q = QgsPointXY(v.x(), v.y())
                    t = g.lineLocatePoint(QgsGeometry.fromPointXY(q))
                    if END_MARGIN < t < g.length() - END_MARGIN and all(j.distance(QgsGeometry.fromPointXY(q)) > JUNCTION_MARGIN for j in junctions):
                        crossings.append((q, kind))
        # 高速道路と隣り合うところは、上面を高速道路の上面より高くしない
        highway_area = QgsGeometry.unaryUnion(highway_geoms)
        for g, _, _, _ in segments:
            t = SIDE_STEP
            while t < g.length() - END_MARGIN:
                p = g.interpolate(t)
                if p.distance(highway_area) < buffer:
                    crossings.append((p.asPoint(), 'beside'))
                t += SIDE_STEP
        limits = {}
        for q, kind in crossings:
            p = QgsGeometry.fromPointXY(q)
            segment = min(segments, key=lambda s: s[0].distance(p))
            points.append(q)
            n = len(points) - 1
            split(segment, segment[0].lineLocatePoint(p), n)
            if kind == 'under':
                limits[n] = (kind, highway_height(q) - thickness)
            elif kind == 'beside':
                limits[n] = (kind, highway_height(q))
            else:
                limits[n] = (kind, ground(q) + 2 * road_thickness - thickness)
        # くぐるところのそばで高速道路と隣り合う点(合流点など)も、くぐる高さまで下げる(高速道路の両側で高さをそろえる)
        unders = [(QgsGeometry.fromPointXY(points[n]), h) for n, (kind, h) in limits.items() if kind == 'under']
        for n, p in enumerate(points):
            g = QgsGeometry.fromPointXY(p)
            if near_highway(p) or g.distance(highway_area) >= buffer or limits.get(n, ('',))[0] == 'over':
                continue
            for u, h in unders:
                if g.distance(u) < 2 * buffer and (n not in limits or limits[n][1] > h):
                    limits[n] = ('under', h)

        # 高さを決める点: 高速道路につながる端は高速道路の高さ、行き止まりの端は上面が一般道の上面
        degree = Counter(n for s in segments for n in s[1:3])
        fixed = {}
        ends = set()
        for n, d in degree.items():
            if n in limits:
                continue
            if near_highway(points[n]):
                fixed[n] = highway_height(points[n])
            elif d == 1:
                fixed[n] = ground(points[n]) + road_thickness - thickness
                ends.add(n)

        # 高速道路から行き止まりの端へ進む向きの辺(最短の経路をたどる)
        adjacent = defaultdict(list)
        for g, a, b, _ in segments:
            adjacent[a].append((b, g.length()))
            adjacent[b].append((a, g.length()))
        downhill = set()
        for start in fixed.keys() - ends:
            for first, length in adjacent[start]:
                distance = {first: length}
                previous = {first: start}
                queue = [(length, first)]
                while queue:
                    d, u = heapq.heappop(queue)
                    if d > distance[u]:
                        continue
                    if u in ends:
                        while u != start:
                            downhill.add((previous[u], u))
                            u = previous[u]
                        break
                    for v, length in adjacent[u]:
                        if v != start and d + length < distance.get(v, np.inf):
                            distance[v] = d + length
                            previous[v] = u
                            heapq.heappush(queue, (d + length, v))

        # 決めた点のあいだを一定の勾配でつなぐ(線の長さの逆数を重みにした連立方程式)
        def solve():
            free = [n for n in degree if n not in fixed]
            index = {n: k for k, n in enumerate(free)}
            a = np.zeros((len(free), len(free)))
            b = np.zeros(len(free))
            for g, u0, v0, _ in segments:
                w = 1 / g.length()
                for u, v in ((u0, v0), (v0, u0)):
                    if u in index:
                        a[index[u], index[u]] += w
                        if v in index:
                            a[index[u], index[v]] -= w
                        else:
                            b[index[u]] += w * fixed[v]
            heights = dict(fixed)
            heights.update(zip(free, np.linalg.solve(a, b)))
            return heights

        # 制限を破る点はその制限の高さに決め、なくなったら上り返す点を 1 つずつ手前の高さに決めて解き直す
        #   上限で決めた点は、上り返すならさらに下げる(端と下限で決めた点は動かさない)
        locked = set(fixed)
        while True:
            heights = solve()
            bad = [(n, h) for n, (kind, h) in limits.items()
                   if n not in fixed and (heights[n] < h if kind == 'over' else heights[n] > h)]
            locked.update(n for n, _ in bad if limits[n][0] == 'over')
            if not bad:
                bad = [(v, heights[u]) for u, v in downhill if v not in locked and heights[v] > heights[u] + 1e-6][:1]
            if not bad:
                break
            fixed.update(bad)

        (sink, dest_id) = self.parameterAsSink(
            parameters, self.OUTPUT, context, lines.fields(),
            QgsWkbTypes.MultiPolygonZ, lines.sourceCrs()
        )

        # 中心線の地物ごとに拡幅して切り抜き、頂点にその中心線のいちばん近い位置の高さを与える
        #   端は平らにし、地物どうしのつなぎ目と高速道路につながる端だけ円を足す
        #   (長い辺は途中でも高さが変わるように分割)
        #   高速道路と重なる部分は除く(スライサーでどちらかが途切れたり、上にかぶったりしないように)
        area = QgsGeometry.unaryUnion([f.geometry() for f in clip.getFeatures()]).difference(QgsGeometry.unaryUnion(highway_geoms))
        for k, feature in enumerate(features):
            if feedback.isCanceled():
                break
            own = [s for s in segments if s[3] == k]
            geom = feature.geometry().buffer(buffer, 8, Qgis.EndCapStyle.Flat, Qgis.JoinStyle.Round, 2)
            discs = [QgsGeometry.fromPointXY(points[n]).buffer(buffer, 8) for n, ks in joints.items() if k in ks]
            geom = QgsGeometry.unaryUnion([geom] + discs).intersection(area)
            # 切り抜き範囲の端にわずかに残ったランプの切れ端(道路幅の正方形より小さい部分)は除く
            geom = QgsGeometry.collectGeometry([g for g in geom.asGeometryCollection() if g.area() >= (2 * buffer) ** 2])
            if geom.isEmpty():
                continue
            geom = geom.densifyByDistance(step)
            geom.get().addZValue(0)
            for i, vertex in enumerate(list(geom.vertices())):
                point = QgsGeometry.fromPointXY(QgsPointXY(vertex.x(), vertex.y()))
                g, a, b, _ = min(own, key=lambda s: s[0].distance(point))
                z = heights[a] + (heights[b] - heights[a]) * g.lineLocatePoint(point) / g.length()
                geom.moveVertex(QgsPoint(vertex.x(), vertex.y(), float(z)), i)
            geom.convertToMultiType()
            out = QgsFeature(feature)
            out.setGeometry(geom)
            sink.addFeature(out, QgsFeatureSink.FastInsert)

        return {self.OUTPUT: dest_id}
