# SPDX-FileCopyrightText: 2026 Naoki IIMURA
# SPDX-License-Identifier: GPL-3.0-or-later

# 必要なモジュールのインポート
import numpy as np
from qgis.PyQt.QtCore import QCoreApplication
from qgis.core import (
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterRasterLayer,
    QgsProcessingParameterNumber,
    QgsProcessingParameterFeatureSink,
    QgsCoordinateTransform,
    QgsFeature,
    QgsFeatureSink,
    QgsGeometry,
    QgsPoint,
    QgsWkbTypes,
)


# クラス定義 (プロセシングフレームワークを継承)
class RoadProfileAlgorithm(QgsProcessingAlgorithm):
    # パラメータに使用するID
    INPUT = 'INPUT'
    LINES = 'LINES'
    BRIDGES = 'BRIDGES'
    DEM = 'DEM'
    WINDOW = 'WINDOW'
    SMOOTH = 'SMOOTH'
    OUTPUT = 'OUTPUT'

    # 多言語対応
    def tr(self, string):
        return QCoreApplication.translate('Processing', string)

    # インスタンス生成
    def createInstance(self):
        return RoadProfileAlgorithm()

    # モジュール名(ユニークID)の定義
    def name(self):
        return 'roadprofile'

    # ツールボックスに表示される名称の定義
    def displayName(self):
        return self.tr('道路の縦断をなだらかにするツール (Road Profile)')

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
            '高速道路などの高架の道路ポリゴンに、谷で落ち込まないなだらかな高さ(Z)をつけます。<br><br>'
            '<b>【処理】</b><br>'
            '中心線に沿って DEM の標高を取り、橋の中心線があればその区間を両端の高さを直線で結んだ高さにし、「谷を埋める幅」より狭いくぼみを埋めてから、「なだらかにする幅」で平滑化します。'
            'ポリゴンの各頂点には、いちばん近い中心線の、その位置の高さを与えます。'
            '道路の横断方向は水平になります。<br><br>'
            '<b>【留意事項】</b><br>'
            '出力の高さは平滑化した地表の高さです。厚みは Blender で上に押し出してつけ、底面は地形まで下ろします。'
            'トンネル部分は中心線から除いておいてください。'
        )

    # ツールの概要(ツールチップとして表示される)
    def shortDescription(self):
        return self.tr('高架の道路に、谷で落ち込まないなだらかな高さをつけます')

    # ツール実行画面の初期化(入力、出力パラメータの指定)
    def initAlgorithm(self, config=None):
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.INPUT,
                self.tr('道路ポリゴン'),
                [QgsProcessing.TypeVectorPolygon]
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.LINES,
                self.tr('道路の中心線'),
                [QgsProcessing.TypeVectorLine]
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSource(
                self.BRIDGES,
                self.tr('橋の中心線(谷を埋める幅より長い橋に)'),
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
                self.WINDOW,
                self.tr('谷を埋める幅 (m)'),
                type=QgsProcessingParameterNumber.Double,
                defaultValue=300.0,
                minValue=0.0
            )
        )
        self.addParameter(
            QgsProcessingParameterNumber(
                self.SMOOTH,
                self.tr('なだらかにする幅 (m)'),
                type=QgsProcessingParameterNumber.Double,
                defaultValue=30.0,
                minValue=0.0
            )
        )
        self.addParameter(
            QgsProcessingParameterFeatureSink(
                self.OUTPUT,
                self.tr('高さつきの道路ポリゴン'),
                QgsProcessing.TypeVectorPolygon
            )
        )

    # 処理アルゴリズムの定義
    def processAlgorithm(self, parameters, context, feedback):
        # パラメータの取得
        source = self.parameterAsSource(parameters, self.INPUT, context)
        lines = self.parameterAsSource(parameters, self.LINES, context)
        bridges = self.parameterAsSource(parameters, self.BRIDGES, context)
        dem = self.parameterAsRasterLayer(parameters, self.DEM, context)
        window = self.parameterAsDouble(parameters, self.WINDOW, context)
        smooth = self.parameterAsDouble(parameters, self.SMOOTH, context)

        provider = dem.dataProvider()
        step = dem.rasterUnitsPerPixelX()
        to_dem = QgsCoordinateTransform(lines.sourceCrs(), dem.crs(), context.transformContext())
        to_lines = QgsCoordinateTransform(source.sourceCrs(), lines.sourceCrs(), context.transformContext())

        # 中心線ごとに、DEMのピクセル間隔で縦断の高さを求める
        profiles = []
        center = QgsGeometry.unaryUnion([f.geometry() for f in lines.getFeatures()]).mergeLines()
        # 続いている橋は1本の橋にまとめる(つなぎ目の高さが谷底にならないように)
        spans = []
        if bridges:
            to_bridges = QgsCoordinateTransform(bridges.sourceCrs(), lines.sourceCrs(), context.transformContext())
            merged = QgsGeometry.unaryUnion([f.geometry() for f in bridges.getFeatures()]).mergeLines()
            if not merged.isEmpty():
                merged.transform(to_bridges)
                spans = merged.asGeometryCollection()
        for part in center.asGeometryCollection():
            distances = np.append(np.arange(0.0, part.length(), step), part.length())
            heights = np.full(len(distances), np.nan)
            for i, d in enumerate(distances):
                point = to_dem.transform(part.interpolate(d).asPoint())
                if not dem.extent().contains(point):
                    continue
                value, ok = provider.sample(point, 1)
                if ok:
                    heights[i] = value
            valid = ~np.isnan(heights)
            if not valid.any():
                continue
            # DEMの外は端の高さで埋める
            heights = np.interp(distances, distances[valid], heights[valid])

            # 橋は両端の高さを直線で結ぶ
            for span in spans:
                if part.distance(span.interpolate(span.length() / 2)) > 1:
                    continue
                a, b = sorted(part.lineLocatePoint(QgsGeometry(p.clone())) for p in (span.constGet().startPoint(), span.constGet().endPoint()))
                inside = (distances > a) & (distances < b)
                heights[inside] = np.interp(distances[inside], [a, b], np.interp([a, b], distances, heights))

            # 谷を埋める(幅 window の最大値をとってから最小値をとる)
            half = int(window / step / 2)
            n = len(heights)
            upper = np.array([heights[max(0, i - half):i + half + 1].max() for i in range(n)])
            heights = np.array([upper[max(0, i - half):i + half + 1].min() for i in range(n)])

            # ガウス関数で平滑化する(端は端の高さを延長)
            sigma = smooth / step
            if sigma > 0:
                radius = int(3 * sigma)
                kernel = np.exp(-0.5 * (np.arange(-radius, radius + 1) / sigma) ** 2)
                heights = np.convolve(np.pad(heights, radius, mode='edge'), kernel / kernel.sum(), 'valid')
            profiles.append((part, distances, heights))

        if not profiles:
            raise QgsProcessingException('道路の中心線が DEM の範囲にありません。')

        (sink, dest_id) = self.parameterAsSink(
            parameters, self.OUTPUT, context, source.fields(),
            QgsWkbTypes.addZ(QgsWkbTypes.multiType(source.wkbType())), source.sourceCrs()
        )

        # ポリゴンの頂点に、いちばん近い中心線の高さを与える(長い辺は途中でも高さが変わるように分割)
        for feature in source.getFeatures():
            if feedback.isCanceled():
                break
            geom = feature.geometry().densifyByDistance(step)
            geom.get().addZValue(0)
            for i, vertex in enumerate(list(geom.vertices())):
                point = QgsGeometry.fromPointXY(to_lines.transform(vertex.x(), vertex.y()))
                part, distances, heights = min(profiles, key=lambda p: p[0].distance(point))
                z = np.interp(part.lineLocatePoint(point), distances, heights)
                geom.moveVertex(QgsPoint(vertex.x(), vertex.y(), float(z)), i)
            geom.convertToMultiType()
            out = QgsFeature(feature)
            out.setGeometry(geom)
            sink.addFeature(out, QgsFeatureSink.FastInsert)

        return {self.OUTPUT: dest_id}
