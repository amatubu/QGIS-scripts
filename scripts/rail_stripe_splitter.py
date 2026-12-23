# SPDX-FileCopyrightText: 2026 Naoki IIMURA
# SPDX-License-Identifier: GPL-3.0-or-later

# 必要なモジュールのインポート
import math
from collections import defaultdict
from qgis.PyQt.QtCore import QCoreApplication, QMetaType
from qgis.core import (
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterExpression,
    QgsProcessingParameterField,
    QgsProcessingParameterNumber,
    QgsProcessingParameterFeatureSink,
    QgsFeature,
    QgsFeatureRequest,
    QgsFeatureSink,
    QgsFields,
    QgsField,
    QgsGeometry,
    QgsPoint,
    QgsPointXY,
    QgsCoordinateTransform,
    QgsWkbTypes,
    Qgis
)
from qgis.analysis import (
    QgsVectorLayerDirector,
    QgsNetworkDistanceStrategy,
    QgsGraphBuilder,
    QgsGraphAnalyzer
)


# クラス定義 (プロセシングフレームワークを継承)
class RailStripeSplitterAlgorithm(QgsProcessingAlgorithm):
    # パラメータに使用するID
    INPUT = 'INPUT'
    NETWORK_FILTER = 'NETWORK_FILTER'
    TUNNEL_FILTER = 'TUNNEL_FILTER'
    POINTS = 'POINTS'
    ROUTE_FIELD = 'ROUTE_FIELD'
    LENGTH = 'LENGTH'
    WIDTH = 'WIDTH'
    OUTPUT = 'OUTPUT'

    # 多言語対応
    def tr(self, string):
        return QCoreApplication.translate('Processing', string)

    # インスタンス生成
    def createInstance(self):
        return RailStripeSplitterAlgorithm()

    # モジュール名(ユニークID)の定義
    def name(self):
        return 'railstripesplitter'

    # ツールボックスに表示される名称の定義
    def displayName(self):
        return self.tr('鉄道ルートの縞分割ツール (Rail Stripe Splitter)')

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
            '鉄道中心線のネットワークから、経路点を順に通る最短経路を1本の線として取り出し、'
            '指定した長さごとに区切って幅をつけたポリゴンを出力します。'
            '複線や引き込み線は経路に含まれないものが自動的に除かれます。<br><br>'
            '<b>【経路点】</b><br>'
            '経路ごとに「経路フィールド」に同じ値を入れた点を、始点・経由点・終点の順に作成します（地物IDの順に通ります）。'
            '始点と終点だけでたいていは足ります。別の線を通ってしまう区間には経由点を追加します。<br><br>'
            '<b>【トンネル】</b><br>'
            'トンネル部分も含めた経路の始点からの距離で区切るため、トンネルの先でも白黒の交互が途切れずに続きます。'
            'トンネル部分のポリゴンは出力されません。<br><br>'
            '<b>【分岐】</b><br>'
            '経路どうしが重なる部分は、先の経路（地物IDの小さい点の経路）を優先し、後の経路からは除きます。'
            '並走している区間で先の経路の脇に残る、バッファ幅（片側）より細い部分も除きます。'
            '分岐する経路の始点は、本線上の分岐点付近に置いてかまいません。<br><br>'
            '<b>【出力】</b><br>'
            '区切りごとのポリゴン。order は経路の始点からの番号、group_id は order を2で割った余り（0と1が交互）です。'
            '区切りは経路に直角な線で切るため、カーブでもパーツ同士に隙間や重なりができません。<br><br>'
            '<b>【留意事項】</b><br>'
            '入力は投影座標系（メートル単位）のレイヤを使用してください。'
        )

    # ツールの概要(ツールチップとして表示される)
    def shortDescription(self):
        return self.tr('鉄道の経路を取り出し、白黒交互のパーツに分割します')

    # ツール実行画面の初期化(入力、出力パラメータの指定)
    def initAlgorithm(self, config=None):
        # 鉄道中心線のレイヤ
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.INPUT,
                self.tr('鉄道中心線レイヤ'),
                [QgsProcessing.TypeVectorLine]
            )
        )
        # 経路探索に使う線の条件(索道を除く)
        self.addParameter(
            QgsProcessingParameterExpression(
                self.NETWORK_FILTER,
                self.tr('経路に使う線の条件'),
                defaultValue='"type" <> \'索道\'',
                parentLayerParameterName=self.INPUT
            )
        )
        # トンネルの条件
        self.addParameter(
            QgsProcessingParameterExpression(
                self.TUNNEL_FILTER,
                self.tr('トンネルの条件'),
                defaultValue='"type" = \'トンネル内の鉄道\'',
                parentLayerParameterName=self.INPUT
            )
        )
        # 経路点のレイヤ
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.POINTS,
                self.tr('経路点レイヤ（始点・経由点・終点）'),
                [QgsProcessing.TypeVectorPoint]
            )
        )
        # 経路を区別するフィールド
        self.addParameter(
            QgsProcessingParameterField(
                self.ROUTE_FIELD,
                self.tr('経路フィールド'),
                defaultValue='route',
                parentLayerParameterName=self.POINTS
            )
        )
        # 区切りの長さ
        self.addParameter(
            QgsProcessingParameterNumber(
                self.LENGTH,
                self.tr('区分長さ (m)'),
                type=QgsProcessingParameterNumber.Double,
                defaultValue=125.0,
                minValue=1.0
            )
        )
        # バッファ幅(片側)
        self.addParameter(
            QgsProcessingParameterNumber(
                self.WIDTH,
                self.tr('バッファ幅・片側 (m)'),
                type=QgsProcessingParameterNumber.Double,
                defaultValue=36.0,
                minValue=0.1
            )
        )
        # 出力
        self.addParameter(
            QgsProcessingParameterFeatureSink(
                self.OUTPUT,
                self.tr('鉄道パーツ'),
                QgsProcessing.TypeVectorPolygon
            )
        )

    # 処理アルゴリズムの定義
    def processAlgorithm(self, parameters, context, feedback):
        # パラメータの取得
        source = self.parameterAsSource(parameters, self.INPUT, context)
        network_filter = self.parameterAsExpression(parameters, self.NETWORK_FILTER, context)
        tunnel_filter = self.parameterAsExpression(parameters, self.TUNNEL_FILTER, context)
        points = self.parameterAsSource(parameters, self.POINTS, context)
        route_field = self.parameterAsString(parameters, self.ROUTE_FIELD, context)
        length = self.parameterAsDouble(parameters, self.LENGTH, context)
        width = self.parameterAsDouble(parameters, self.WIDTH, context)

        # 経路探索に使う線だけを取り出したレイヤを作る
        network = source.materialize(QgsFeatureRequest().setFilterExpression(network_filter))

        # トンネルの線を集めて、グラフの許容誤差(0.5m)だけ太らせておく(経路の区間がトンネルかどうかの判定用)
        tunnels = [f.geometry() for f in source.getFeatures(QgsFeatureRequest().setFilterExpression(tunnel_filter))]
        tunnel_engine = None
        if tunnels:
            tunnel_area = QgsGeometry.unaryUnion(tunnels).buffer(0.5, 4)
            tunnel_engine = QgsGeometry.createGeometryEngine(tunnel_area.constGet())
            tunnel_engine.prepareGeometry()

        # 経路点を経路ごとに地物IDの順で集める(座標は鉄道レイヤの座標系に変換)
        transform = QgsCoordinateTransform(points.sourceCrs(), source.sourceCrs(), context.transformContext())
        routes = defaultdict(list)
        request = QgsFeatureRequest().addOrderBy('$id')
        for f in points.getFeatures(request):
            routes[f[route_field]].append(QgsPointXY(transform.transform(f.geometry().asPoint())))

        # ネットワークのグラフを作成(端点のずれは0.5mまで許容)
        #   経路点はグラフ上の最寄りの線に結び付けられる
        director = QgsVectorLayerDirector(network, -1, '', '', '', QgsVectorLayerDirector.DirectionBoth)
        director.addStrategy(QgsNetworkDistanceStrategy())
        builder = QgsGraphBuilder(source.sourceCrs(), True, 0.5)
        all_points = [p for pts in routes.values() for p in pts]
        tied_points = director.makeGraph(builder, all_points, feedback)
        graph = builder.graph()

        # 出力レイヤの準備
        fields = QgsFields()
        fields.append(QgsField('route', QMetaType.Type.QString))
        fields.append(QgsField('order', QMetaType.Type.Int))
        fields.append(QgsField('group_id', QMetaType.Type.Int))
        (sink, dest_id) = self.parameterAsSink(
            parameters, self.OUTPUT, context, fields, QgsWkbTypes.MultiPolygon, source.sourceCrs()
        )

        tied_index = 0
        # 先に処理した経路の範囲(後の経路から差し引く)
        taken = None
        for route, route_points in routes.items():
            if feedback.isCanceled():
                break
            if len(route_points) < 2:
                raise QgsProcessingException(f'経路 {route} の経路点が2つ未満です。')
            tied = tied_points[tied_index:tied_index + len(route_points)]
            tied_index += len(route_points)

            # 経路点を順にたどる最短経路をつないで1本の線にする
            path = [tied[0]]
            for start, end in zip(tied, tied[1:]):
                start_id = graph.findVertex(start)
                end_id = graph.findVertex(end)
                tree, cost = QgsGraphAnalyzer.dijkstra(graph, start_id, 0)
                if tree[end_id] == -1 and start_id != end_id:
                    raise QgsProcessingException(f'経路 {route} の経路点がネットワークでつながっていません。')
                section = []
                vertex = end_id
                while vertex != start_id:
                    section.append(graph.vertex(vertex).point())
                    vertex = graph.edge(tree[vertex]).fromVertex()
                path.extend(reversed(section))
            line = QgsGeometry.fromPolylineXY(path)
            total = line.length()
            feedback.pushInfo(f'経路 {route}: {total:.0f} m')

            # トンネル部分を除いた線に幅をつける
            #   経路がたどったトンネルの区間だけを除く(上や下を交差するだけのトンネルでは途切れさせない)
            visible_parts = [[path[0]]]
            for p, q in zip(path, path[1:]):
                mid = QgsPoint((p.x() + q.x()) / 2, (p.y() + q.y()) / 2)
                if tunnel_engine and tunnel_engine.intersects(mid):
                    if len(visible_parts[-1]) > 1:
                        visible_parts.append([])
                    visible_parts[-1] = [q]
                else:
                    visible_parts[-1].append(q)
            visible = QgsGeometry.fromMultiPolylineXY([part for part in visible_parts if len(part) > 1])
            band = visible.buffer(width, 1, Qgis.EndCapStyle.Flat, Qgis.JoinStyle.Miter, 2.0)
            pieces = band.asGeometryCollection()

            # 先の経路と重なる部分を除き、その脇に残る細い部分も削る(縮めてから戻す)
            own = None
            if taken:
                own = band.difference(taken)
                own = own.buffer(-width / 2, 1, Qgis.EndCapStyle.Flat, Qgis.JoinStyle.Miter, 2.0)
                own = own.buffer(width / 2, 1, Qgis.EndCapStyle.Flat, Qgis.JoinStyle.Miter, 2.0)

            # 区切り位置で経路に直角な線を引き、ポリゴンを切り分ける
            #   直角線の長さは片側で幅の2倍とし、隣の区切りの線と交わらないようにする
            reach = width * 2
            distance = length
            while distance < total:
                center = line.interpolate(distance).asPoint()
                # interpolateAngle は北から時計回りの角度なので、進行方向に直角な向きは (cos, -sin)
                angle = line.interpolateAngle(distance)
                dx = reach * math.cos(angle)
                dy = -reach * math.sin(angle)
                cut = [QgsPointXY(center.x() - dx, center.y() - dy), QgsPointXY(center.x() + dx, center.y() + dy)]
                cut_geom = QgsGeometry.fromPolylineXY(cut)
                split_pieces = []
                for piece in pieces:
                    if piece.intersects(cut_geom):
                        result, new_pieces, _ = piece.splitGeometry(cut, False)
                        split_pieces.extend(new_pieces)
                    split_pieces.append(piece)
                pieces = split_pieces
                distance += length

            # 切り分けたポリゴンを、経路の始点からの距離で区切り番号に振り分ける
            #   直角線が経路の別の場所を余計に切っても、同じ番号どうしで結合されるので問題ない
            stripes = defaultdict(list)
            for piece in pieces:
                order = int(line.lineLocatePoint(piece.pointOnSurface()) // length)
                stripes[order].append(piece)

            for order in sorted(stripes):
                stripe = QgsGeometry.unaryUnion(stripes[order])
                if own:
                    stripe = stripe.intersection(own)
                    if stripe.isEmpty():
                        continue
                feature = QgsFeature(fields)
                feature.setGeometry(stripe)
                feature.setAttributes([str(route), order, order % 2])
                sink.addFeature(feature, QgsFeatureSink.FastInsert)
            taken = taken.combine(band) if taken else band

        return {self.OUTPUT: dest_id}
