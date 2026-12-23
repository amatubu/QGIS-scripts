# SPDX-FileCopyrightText: 2026 Naoki IIMURA
# SPDX-License-Identifier: GPL-3.0-or-later

# 必要なモジュールのインポート
import heapq

from qgis.PyQt.QtCore import QCoreApplication, QMetaType
from qgis.core import (
    QgsCoordinateTransform,
    QgsFeature,
    QgsFeatureRequest,
    QgsFeatureSink,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsPointXY,
    QgsRectangle,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterExtent,
    QgsProcessingParameterFeatureSink,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterMultipleLayers,
    QgsProcessingParameterNumber,
    QgsProcessingParameterRasterLayer,
    QgsSpatialIndex,
    QgsWkbTypes,
)

# 線のレイヤに次の欄があれば、川の中心線だけを使う
LINE_FILTERS = [
    ('type', ['一条河川']),             # 基盤地図情報の WL(水涯線)
    ('ftCode', [5301, 5321]),           # 地理院ベクトルタイルの river(河川中心線・人工水路)
]


def polygon_parts(geometry):
    """マルチポリゴンを1つずつのポリゴンにする"""
    if geometry.isEmpty():
        return []
    return [g for g in geometry.asGeometryCollection()
            if g.type() == QgsWkbTypes.GeometryType.PolygonGeometry and g.area() > 0]


def line_parts(geometry):
    """線を1本ずつにする(点などは捨てる)"""
    if geometry.isEmpty():
        return []
    return [g for g in geometry.asGeometryCollection()
            if g.type() == QgsWkbTypes.GeometryType.LineGeometry and g.length() > 0]


# クラス定義 (プロセシングフレームワークを継承)
class RiverLineConnectAlgorithm(QgsProcessingAlgorithm):
    # パラメータに使用するID
    RIVERS = 'RIVERS'
    LINES = 'LINES'
    DEM = 'DEM'
    LAKES = 'LAKES'
    SEA = 'SEA'
    WATER = 'WATER'
    EXTENT = 'EXTENT'
    SNAP = 'SNAP'
    RISE = 'RISE'
    MAX_LENGTH = 'MAX_LENGTH'
    OUTPUT = 'OUTPUT'
    WATER_USED = 'WATER_USED'
    FLOATING = 'FLOATING'

    # 多言語対応
    def tr(self, string):
        return QCoreApplication.translate('Processing', string)

    # インスタンス生成
    def createInstance(self):
        return RiverLineConnectAlgorithm()

    # モジュール名(ユニークID)の定義
    def name(self):
        return 'riverlineconnect'

    # ツールボックスに表示される名称の定義
    def displayName(self):
        return self.tr('浮いた川をつなぐ線の選択 (River Line Connect)')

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
            '川の面(水域)のうち、湖・海につながっていない「浮いた川」を探し、一条河川の線をたどって'
            '湖・海までつなぐ線を選びます。一条河川の線は全部入れると多すぎるので、浮いた川をつなぐ分だけを選びます。<br><br>'
            '<b>【処理の流れ】</b><br>'
            '1. 川の面のうち、つながった塊が湖・海の面に接していないものを浮いた川とします。<br>'
            '2. 一条河川の線を範囲で切り抜き、分岐ごとに区切って、端の標高を DEM から取ります。'
            '線の端が面から「線の端を面につなぐ距離」以内にあれば、その面につながっているとみなします。<br>'
            '3. 浮いた川から、次の2つの向きに、いちばん短い経路を探します。上りと下りを混ぜた経路は使いません'
            '(合流点を越えて別の支流をさかのぼらないため)。<br>'
            '　・上流へだけ: 湖(湖から流れ出る川)<br>'
            '　・下流へだけ: 湖・海・湖や海につながった川・範囲の端のうち、最初に着くところ。'
            '範囲の端に着いたときは、範囲の外でどこにつながるかわからないので、線は選ばずに「つながらない(範囲の外へ)」にします<br>'
            '　上り下りは DEM の標高で決めます。DEM のぶれを見込んで「許す上り」までは逆向きにも進みます。'
            '途中は、ほかの川の面や「通り抜けられる水域」の面を通り抜けられます。<br><br>'
            '<b>【出力】</b><br>'
            '・つなぐ線: 選んだ線。route は行き先(上流の湖・下流の湖・下流の海・下流の川)、group は浮いた川の番号、'
            'route_len は経路全体の長さ、length は線の長さ。<br>'
            '・通り抜けた水域: 経路が通り抜けた「通り抜けられる水域」の面(川の面に含まれていないもの)。'
            '模型に入れるなら川の面に足してください。<br>'
            '・浮いた川: 浮いた川の面。routes はつないだ行き先と経路の長さ、status は「つないだ」「つながらない(線が届いていない)」'
            '「つながらない(範囲の外へ)」「つながらない(行き先なし)」のどれか。線が届いていないときは、線のデータの範囲や「線の端を面につなぐ距離」を確かめてください。<br><br>'
            '<b>【留意事項】</b><br>'
            '・一条河川の線は、基盤地図情報の WL(type が「一条河川」のものだけを使います。図郭ごとのレイヤをまとめて選べます)か、'
            '地理院ベクトルタイルの river(ftCode 5301・5321 だけを使います)を入れます。どちらの欄もないレイヤは全部の線を使います。<br>'
            '・線は川の面の範囲だけでなく、海や湖まで届く範囲を用意してください。範囲の初期値は DEM と線のデータが両方ある範囲で、'
            'その端に着いた経路は「範囲の外へ」になります。地理院ベクトルタイルの線は、範囲にかかる線を範囲の外まで残しているので、'
            '範囲にはダウンロードした範囲(模型の範囲など)を指定してください。<br>'
            '・選んだ線は、今までどおり「川(線)幅処理」の幅で太らせて使います。<br>'
            '・座標系は川の面のレイヤに合わせます。投影座標系(m)にしてください。'
        )

    # ツールの概要(ツールチップとして表示される)
    def shortDescription(self):
        return self.tr('湖・海につながっていない川の面を、一条河川の線で湖・海までつなぐ線を選びます')

    # ツール実行画面の初期化(入力パラメータの指定)
    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource(
            self.RIVERS, self.tr('川の面(模型に入れる川)'), [QgsProcessing.SourceType.TypeVectorPolygon]))
        self.addParameter(QgsProcessingParameterMultipleLayers(
            self.LINES, self.tr('一条河川の線(図郭ごとのレイヤをまとめて選べます)'), QgsProcessing.SourceType.TypeVectorLine))
        self.addParameter(QgsProcessingParameterRasterLayer(self.DEM, self.tr('DEM')))
        self.addParameter(QgsProcessingParameterFeatureSource(
            self.LAKES, self.tr('湖の面'), [QgsProcessing.SourceType.TypeVectorPolygon], optional=True))
        self.addParameter(QgsProcessingParameterFeatureSource(
            self.SEA, self.tr('海の面'), [QgsProcessing.SourceType.TypeVectorPolygon], optional=True))
        self.addParameter(QgsProcessingParameterFeatureSource(
            self.WATER, self.tr('通り抜けられる水域(間引く前の川など)'),
            [QgsProcessing.SourceType.TypeVectorPolygon], optional=True))
        self.addParameter(QgsProcessingParameterExtent(
            self.EXTENT, self.tr('範囲(空なら DEM と線のデータが両方ある範囲)'), optional=True))
        self.addParameter(QgsProcessingParameterNumber(
            self.SNAP, self.tr('線の端を面につなぐ距離 (m)'), QgsProcessingParameterNumber.Type.Double, 3.0, minValue=0.01))
        self.addParameter(QgsProcessingParameterNumber(
            self.RISE, self.tr('許す上り (m、DEM のぶれの分)'), QgsProcessingParameterNumber.Type.Double, 1.0, minValue=0))
        self.addParameter(QgsProcessingParameterNumber(
            self.MAX_LENGTH, self.tr('つなぐ線の最大の長さ (m、0 なら制限なし)'),
            QgsProcessingParameterNumber.Type.Double, 20000.0, minValue=0))
        self.addParameter(QgsProcessingParameterFeatureSink(
            self.OUTPUT, self.tr('つなぐ線'), QgsProcessing.SourceType.TypeVectorLine))
        self.addParameter(QgsProcessingParameterFeatureSink(
            self.WATER_USED, self.tr('通り抜けた水域'), QgsProcessing.SourceType.TypeVectorPolygon, optional=True))
        self.addParameter(QgsProcessingParameterFeatureSink(
            self.FLOATING, self.tr('浮いた川'), QgsProcessing.SourceType.TypeVectorPolygon, optional=True))

    def read_polygons(self, parameters, name, context, crs):
        """面のレイヤを川の面の座標系で読み、1つずつのポリゴンにする"""
        source = self.parameterAsSource(parameters, name, context)
        if source is None:
            return []
        request = QgsFeatureRequest().setDestinationCrs(crs, context.transformContext())
        result = []
        for f in source.getFeatures(request):
            if f.hasGeometry():
                result.extend(polygon_parts(f.geometry().makeValid()))
        return result

    # 処理アルゴリズムの定義
    def processAlgorithm(self, parameters, context, feedback):
        rivers_source = self.parameterAsSource(parameters, self.RIVERS, context)
        line_layers = self.parameterAsLayerList(parameters, self.LINES, context)
        if not line_layers:
            raise QgsProcessingException('一条河川の線のレイヤを選んでください。')
        dem = self.parameterAsRasterLayer(parameters, self.DEM, context)
        snap = self.parameterAsDouble(parameters, self.SNAP, context)
        rise = self.parameterAsDouble(parameters, self.RISE, context)
        max_length = self.parameterAsDouble(parameters, self.MAX_LENGTH, context) or float('inf')
        crs = rivers_source.sourceCrs()
        if crs.isGeographic():
            raise QgsProcessingException('川の面はメートル単位の座標系(平面直角座標系など)のレイヤにしてください。')
        if parameters.get(self.EXTENT):
            extent = self.parameterAsExtent(parameters, self.EXTENT, context, crs)
        else:
            # DEM と線のデータが両方ある範囲(線のデータの端を範囲の端とみなす)
            extent = QgsCoordinateTransform(dem.crs(), crs, context.transformContext()).transformBoundingBox(dem.extent())
            line_extent = QgsRectangle()
            line_extent.setNull()
            for layer in line_layers:
                line_extent.combineExtentWith(QgsCoordinateTransform(layer.crs(), crs, context.transformContext())
                                              .transformBoundingBox(layer.extent()))
            extent = extent.intersect(line_extent)
            feedback.pushInfo(f'範囲: {extent.toString(0)}(DEM と線のデータが両方ある範囲)')
        frame = QgsGeometry.fromRect(extent)
        frame_line = QgsGeometry.fromPolylineXY(frame.asPolygon()[0])

        # 面を読む。種類ごとに番号をつける
        feedback.setProgressText('面を読んでいます')
        rivers = self.read_polygons(parameters, self.RIVERS, context, crs)
        lakes = self.read_polygons(parameters, self.LAKES, context, crs)
        seas = self.read_polygons(parameters, self.SEA, context, crs)
        water = self.read_polygons(parameters, self.WATER, context, crs)
        if rivers:
            # 川の面に含まれている部分は、通り抜けられる水域から除く
            river_union = QgsGeometry.unaryUnion(rivers)
            water = [p for w in water for p in polygon_parts(w.difference(river_union)) if p.area() > 1]
        polys = ([('river', g) for g in rivers] + [('lake', g) for g in lakes]
                 + [('sea', g) for g in seas] + [('water', g) for g in water] + [('edge', frame_line)])
        kinds = [k for k, _ in polys]
        zones = [g.buffer(snap, 4) if k != 'edge' else g.buffer(0.5, 4) for k, g in polys]
        index = QgsSpatialIndex()
        for i, z in enumerate(zones):
            index.addFeature(i, z.boundingBox())
        feedback.pushInfo(f'川 {len(rivers)} 個、湖 {len(lakes)} 個、海 {len(seas)} 個、通り抜けられる水域 {len(water)} 個')
        feedback.setProgress(10)

        # 接している面どうしをつなぐ(湖・海・範囲の端は通り抜けないので、行き先としてだけつなぐ)
        touching = {i: set() for i in range(len(polys))}
        for i in range(len(polys)):
            if kinds[i] == 'edge':
                continue
            for j in index.intersects(zones[i].boundingBox()):
                if j > i and kinds[j] != 'edge' and zones[i].intersects(zones[j]):
                    touching[i].add(j)
                    touching[j].add(i)

        # 川の面のつながった塊を作り、湖・海に接していない塊を浮いた川とする
        groups = []
        seen = set()
        for i in range(len(rivers)):
            if i in seen:
                continue
            stack, members = [i], []
            seen.add(i)
            while stack:
                u = stack.pop()
                members.append(u)
                for v in touching[u]:
                    if kinds[v] == 'river' and v not in seen:
                        seen.add(v)
                        stack.append(v)
            groups.append(members)
        connected = set()
        floating = []
        for members in groups:
            if any(kinds[v] in ('lake', 'sea') for u in members for v in touching[u]):
                connected.update(members)
            elif any(rivers[u].intersects(frame) for u in members):
                floating.append(members)
        feedback.pushInfo(f'川の塊 {len(groups)} 個のうち、浮いた川 {len(floating)} 個')
        feedback.setProgress(20)

        # 一条河川の線を範囲で切り抜き、分岐ごとに区切る
        feedback.setProgressText('線を区切っています')
        request = QgsFeatureRequest().setDestinationCrs(crs, context.transformContext()).setFilterRect(extent)
        pieces = []
        for layer in line_layers:
            filter_field, filter_values = next(
                ((f, v) for f, v in LINE_FILTERS if layer.fields().lookupField(f) >= 0), (None, None))
            count = len(pieces)
            for f in layer.getFeatures(request):
                if not f.hasGeometry():
                    continue
                if filter_field and f[filter_field] not in filter_values:
                    continue
                pieces.extend(line_parts(f.geometry().intersection(frame)))
            used = f'{filter_field} が {"・".join(map(str, filter_values))} のもの' if filter_field else 'すべての線'
            feedback.pushInfo(f'{layer.name()}: {used}、{len(pieces) - count} 本')
        if not pieces:
            raise QgsProcessingException('範囲の中に一条河川の線がありません。')
        segments = line_parts(QgsGeometry.unaryUnion(pieces))  # 交わるところで区切られる
        feedback.pushInfo(f'線 {len(pieces)} 本を {len(segments)} 区間に区切りました')
        feedback.setProgress(35)

        # 区間の端を、面か点の節点にする。端の標高を DEM から取る
        feedback.setProgressText('標高を取っています')
        to_dem = QgsCoordinateTransform(crs, dem.crs(), context.transformContext())
        provider = dem.dataProvider()

        def elevation(point):
            value, ok = provider.sample(to_dem.transform(point), 1)
            return value if ok else None

        def node(point):
            geometry = QgsGeometry.fromPointXY(point)
            hits = sorted(k for k in index.intersects(geometry.boundingBox()) if zones[k].contains(geometry))
            if hits:
                # 川の面を優先し、次に湖・海、通り抜けられる水域、範囲の端
                order = {'river': 0, 'lake': 1, 'sea': 1, 'water': 2, 'edge': 3}
                return ('poly', min(hits, key=lambda k: (order[kinds[k]], k)))
            return ('pt', round(point.x(), 2), round(point.y(), 2))

        # 区間の両端の節点を求め、分岐(または面)から分岐までの区間をひと続きにする。
        # 短い区間ごとに上り下りを決めると、谷の DEM のぶれで向きを取り違えるため
        ends = []
        degree = {}
        total = len(segments) or 1
        for n, g in enumerate(segments):
            if feedback.isCanceled():
                break
            line = g.asPolyline()
            a, b = node(line[0]), node(line[-1])
            ends.append((a, b, line[0], line[-1]))
            if a != b:
                for v in (a, b):
                    degree[v] = degree.get(v, 0) + 1
            feedback.setProgress(35 + 30 * n / total)
        at = {}
        for n, (a, b, _, _) in enumerate(ends):
            if a != b:
                at.setdefault(a, []).append(n)
                at.setdefault(b, []).append(n)

        def passes(v):
            return v[0] == 'pt' and degree.get(v) == 2  # 分岐でも面でもない、ただの継ぎ目

        chains = []  # (始まりの節点, 終わりの節点, 始まりの点, 終わりの点, 区間の番号, 長さ)
        done = set()
        for n, (a, b, pa, pb) in enumerate(ends):
            if n in done or a == b:
                continue
            # 継ぎ目でない端まで両側にのばす
            members = [n]
            done.add(n)
            sides = []
            for start, point in ((a, pa), (b, pb)):
                current, current_point, previous = start, point, n
                while passes(current):
                    following = [m for m in at[current] if m != previous and m not in done]
                    if not following:
                        break
                    m = following[0]
                    done.add(m)
                    members.append(m)
                    ma, mb, mpa, mpb = ends[m]
                    current, current_point = (mb, mpb) if ma == current else (ma, mpa)
                    previous = m
                sides.append((current, current_point))
            (start, start_point), (end, end_point) = sides
            if start != end:
                chains.append((start, end, start_point, end_point, members,
                               sum(segments[m].length() for m in members)))
        feedback.pushInfo(f'分岐から分岐までの線 {len(chains)} 本')
        line_ends = {c[0] for c in chains} | {c[1] for c in chains}  # 線が届いている節点

        down, up = {}, {}
        for a, b, pa, pb, members, length in chains:
            za, zb = elevation(pa), elevation(pb)
            if za is None or zb is None or zb <= za + rise:
                down.setdefault(a, []).append((b, length, members))
            if za is None or zb is None or za <= zb + rise:
                down.setdefault(b, []).append((a, length, members))
            if za is None or zb is None or zb >= za - rise:
                up.setdefault(a, []).append((b, length, members))
            if za is None or zb is None or za >= zb - rise:
                up.setdefault(b, []).append((a, length, members))
        feedback.setProgress(75)
        for i, others in touching.items():
            for j in others:
                for graph in (down, up):
                    graph.setdefault(('poly', i), []).append((('poly', j), 0.0, None))

        lake_nodes = {('poly', i) for i, k in enumerate(kinds) if k == 'lake'}
        down_goals = lake_nodes | {('poly', i) for i, k in enumerate(kinds) if k in ('sea', 'edge')} \
            | {('poly', i) for i in connected}
        names = {'lake': '下流の湖', 'sea': '下流の海', 'river': '下流の川'}

        # 線の出力
        fields = QgsFields()
        for name, kind in [('route', QMetaType.Type.QString), ('group', QMetaType.Type.Int),
                           ('route_len', QMetaType.Type.Double), ('length', QMetaType.Type.Double)]:
            fields.append(QgsField(name, kind))
        sink, dest_id = self.parameterAsSink(parameters, self.OUTPUT, context, fields,
                                             QgsWkbTypes.Type.MultiLineString, crs)
        water_fields = QgsFields()
        water_fields.append(QgsField('group', QMetaType.Type.Int))
        water_fields.append(QgsField('area', QMetaType.Type.Double))
        water_sink, water_id = self.parameterAsSink(parameters, self.WATER_USED, context, water_fields,
                                                    QgsWkbTypes.Type.MultiPolygon, crs)
        floating_fields = QgsFields()
        for name, kind in [('group', QMetaType.Type.Int), ('routes', QMetaType.Type.QString),
                           ('status', QMetaType.Type.QString), ('area', QMetaType.Type.Double)]:
            floating_fields.append(QgsField(name, kind))
        floating_sink, floating_id = self.parameterAsSink(parameters, self.FLOATING, context, floating_fields,
                                                          QgsWkbTypes.Type.MultiPolygon, crs)

        feedback.setProgressText('経路を探しています')
        used_segments = {}
        used_water = {}
        joined = 0
        for number, members in enumerate(floating, 1):
            sources = {('poly', u) for u in members}
            routes = []
            outside = None
            for graph, goals, upward in ((up, lake_nodes, True), (down, down_goals, False)):
                found = self.find(graph, sources, goals, kinds, max_length)
                if found is None:
                    continue
                goal, length, path, passed = found
                if kinds[goal] == 'edge':
                    # 範囲の外でどこにつながるかわからないので、線は選ばない
                    outside = length
                    continue
                route = '上流の湖' if upward else names[kinds[goal]]
                routes.append(f'{route} {length:.0f} m')
                for s in path:
                    used_segments.setdefault(s, []).append((route, number, length))
                for p in passed:
                    if kinds[p] == 'water':
                        used_water.setdefault(p, number)
            if routes:
                joined += 1
                status = 'つないだ'
            elif outside is not None:
                status = 'つながらない(範囲の外へ)'
            elif sources & line_ends:
                status = 'つながらない(行き先なし)'
            else:
                status = 'つながらない(線が届いていない)'
            message = '、'.join(routes) if routes else status
            if outside is not None:
                message += f'(下流は {outside:.0f} m で範囲の外へ出るので、その線は選ばない)'
            feedback.pushInfo(f'浮いた川 {number}: {message}')
            if floating_sink is not None:
                f = QgsFeature(floating_fields)
                geometry = QgsGeometry.unaryUnion([rivers[u] for u in members])
                f.setGeometry(geometry)
                f.setAttributes([number, '、'.join(routes), status, geometry.area()])
                floating_sink.addFeature(f, QgsFeatureSink.Flag.FastInsert)

        for s, uses in used_segments.items():
            f = QgsFeature(fields)
            f.setGeometry(segments[s])
            route, number, length = uses[0]
            f.setAttributes(['・'.join(sorted({u[0] for u in uses})), number, round(length, 1),
                             round(segments[s].length(), 1)])
            sink.addFeature(f, QgsFeatureSink.Flag.FastInsert)
        if water_sink is not None:
            for p, number in used_water.items():
                f = QgsFeature(water_fields)
                f.setGeometry(polys[p][1])
                f.setAttributes([number, round(polys[p][1].area(), 1)])
                water_sink.addFeature(f, QgsFeatureSink.Flag.FastInsert)

        total_length = sum(segments[s].length() for s in used_segments)
        feedback.pushInfo(f'浮いた川 {len(floating)} 個のうち {joined} 個をつなぎました。'
                          f'選んだ線 {len(used_segments)} 区間(長さ {total_length / 1000:.2f} km)、'
                          f'通り抜けた水域 {len(used_water)} 個')
        results = {self.OUTPUT: dest_id}
        if water_sink is not None:
            results[self.WATER_USED] = water_id
        if floating_sink is not None:
            results[self.FLOATING] = floating_id
        return results

    @staticmethod
    def find(graph, sources, goals, kinds, max_length):
        """sources から goals のどれかまでのいちばん短い経路。(着いた面, 長さ, 区間の番号, 通った面)"""
        dist = {s: 0.0 for s in sources}
        prev = {}
        heap = [(0.0, s) for s in sources]
        heapq.heapify(heap)
        while heap:
            d, u = heapq.heappop(heap)
            if d > dist.get(u, float('inf')):
                continue
            if u in goals and u not in sources:
                goal = u[1]
                path, passed = [], []
                while u not in sources:
                    u, segment = prev[u]
                    if segment is not None:
                        path.extend(segment)
                    if u[0] == 'poly' and u not in sources:
                        passed.append(u[1])
                return goal, d, path, passed
            if u[0] == 'poly' and kinds[u[1]] in ('lake', 'sea', 'edge'):
                continue  # 湖・海・範囲の端は通り抜けない
            for v, w, segment in graph.get(u, []):
                nd = d + w
                if nd <= max_length and nd < dist.get(v, float('inf')):
                    dist[v] = nd
                    prev[v] = (u, segment)
                    heapq.heappush(heap, (nd, v))
        return None
