# SPDX-FileCopyrightText: 2026 Naoki IIMURA
# SPDX-License-Identifier: GPL-3.0-or-later

# 必要なモジュールのインポート
import numpy as np
from osgeo import gdal, ogr
from qgis.PyQt.QtCore import QCoreApplication, QMetaType
from qgis.core import (
    QgsFeature,
    QgsFeatureSink,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsProcessingAlgorithm,
    QgsProcessingParameterRasterLayer,
    QgsProcessingParameterExtent,
    QgsProcessingParameterNumber,
    QgsProcessingParameterFeatureSink,
    QgsWkbTypes,
)


# クラス定義 (プロセシングフレームワークを継承)
class ContourPolygonsAlgorithm(QgsProcessingAlgorithm):
    # パラメータに使用するID
    DEM = 'DEM'
    EXTENT = 'EXTENT'
    SCALE = 'SCALE'
    INTERVAL = 'INTERVAL'
    INDEX = 'INDEX'
    MAIN_WIDTH = 'MAIN_WIDTH'
    INDEX_WIDTH = 'INDEX_WIDTH'
    HOLE = 'HOLE'
    OUTPUT = 'OUTPUT'

    # 多言語対応
    def tr(self, string):
        return QCoreApplication.translate('Processing', string)

    # インスタンス生成
    def createInstance(self):
        return ContourPolygonsAlgorithm()

    # モジュール名(ユニークID)の定義
    def name(self):
        return 'contourpolygons'

    # ツールボックスに表示される名称の定義
    def displayName(self):
        return self.tr('等高線を色分け用のポリゴンにするツール (Contour Polygons)')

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
            'DEM から等高線を作り、模型上の線の幅(mm)のポリゴンにします。'
            '主曲線は kind = main、計曲線は kind = index です。'
            '一括処理の [color] に layer と field = "kind" で指定し、classes に contour を書くと、'
            '等高線の高さの層だけの板になります。<br><br>'
            '<b>【入力】</b><br>'
            '・DEM: 等高線を作る標高のラスタ。細かな凹凸を拾わないよう、軽くならしてから等高線を作ります<br>'
            '・範囲: 模型の範囲(空なら DEM 全体)<br>'
            '・縮尺: 模型の縮尺の分母(サイズ計算用.xlsx の G2)。線の幅 (mm) を地上の幅に直すのに使います<br>'
            '・主曲線の間隔・計曲線の間隔 (m)<br>'
            '・穴の最小幅 (mm): 小さな閉じた等高線のうち、内側の穴がこれより細くなるものは省きます<br><br>'
            '<b>【留意事項】</b><br>'
            '等高線が詰まったところではポリゴンどうしがつながったり、主曲線と計曲線が重なったりしますが、'
            'classes に contour を書いた板では、それぞれの等高線の高さの層にしか色がつかないので、線は分かれたままです。'
        )

    # ツールの概要(ツールチップとして表示される)
    def shortDescription(self):
        return self.tr('DEM から等高線を作り、線の幅のポリゴンにします')

    # ツール実行画面の初期化(入力、出力パラメータの指定)
    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterRasterLayer(self.DEM, self.tr('DEM')))
        self.addParameter(QgsProcessingParameterExtent(self.EXTENT, self.tr('範囲(模型の範囲)'), optional=True))
        self.addParameter(QgsProcessingParameterNumber(self.SCALE, self.tr('縮尺 (1/n)'), type=QgsProcessingParameterNumber.Double, defaultValue=20000, minValue=1))
        self.addParameter(QgsProcessingParameterNumber(self.INTERVAL, self.tr('主曲線の間隔 (m)'), type=QgsProcessingParameterNumber.Double, defaultValue=10, minValue=0.1))
        self.addParameter(QgsProcessingParameterNumber(self.INDEX, self.tr('計曲線の間隔 (m)'), type=QgsProcessingParameterNumber.Double, defaultValue=50, minValue=0.1))
        self.addParameter(QgsProcessingParameterNumber(self.MAIN_WIDTH, self.tr('主曲線の幅 (mm)'), type=QgsProcessingParameterNumber.Double, defaultValue=0.4, minValue=0.01))
        self.addParameter(QgsProcessingParameterNumber(self.INDEX_WIDTH, self.tr('計曲線の幅 (mm)'), type=QgsProcessingParameterNumber.Double, defaultValue=0.7, minValue=0.01))
        self.addParameter(QgsProcessingParameterNumber(self.HOLE, self.tr('穴の最小幅 (mm)'), type=QgsProcessingParameterNumber.Double, defaultValue=0.2, minValue=0))
        self.addParameter(QgsProcessingParameterFeatureSink(self.OUTPUT, self.tr('等高線のポリゴン')))

    # 処理アルゴリズムの定義
    def processAlgorithm(self, parameters, context, feedback):
        layer = self.parameterAsRasterLayer(parameters, self.DEM, context)
        extent = self.parameterAsExtent(parameters, self.EXTENT, context, layer.crs()) if parameters.get(self.EXTENT) else layer.extent()
        m_per_mm = self.parameterAsDouble(parameters, self.SCALE, context) / 1000
        interval = self.parameterAsDouble(parameters, self.INTERVAL, context)
        index = self.parameterAsDouble(parameters, self.INDEX, context)
        widths = {False: self.parameterAsDouble(parameters, self.MAIN_WIDTH, context) * m_per_mm,
                  True: self.parameterAsDouble(parameters, self.INDEX_WIDTH, context) * m_per_mm}
        hole = self.parameterAsDouble(parameters, self.HOLE, context) * m_per_mm

        # 範囲の外まで少し広く、DEM の格子のまま読み、縦横に 1:2:1 の重みでならす
        pixel = layer.rasterUnitsPerPixelX()
        margin = max(widths.values()) + pixel * 4
        dem = gdal.Warp('', layer.source(), format='MEM', outputType=gdal.GDT_Float32, xRes=pixel, yRes=pixel, targetAlignedPixels=True,
                        outputBounds=[extent.xMinimum() - margin, extent.yMinimum() - margin, extent.xMaximum() + margin, extent.yMaximum() + margin])
        band = dem.GetRasterBand(1)
        z = band.ReadAsArray().astype(float)
        padded = np.pad(z, 1, mode='edge')
        z = (padded[:-2] + 2 * padded[1:-1] + padded[2:]) / 4
        z = (z[:, :-2] + 2 * z[:, 1:-1] + z[:, 2:]) / 4
        band.WriteArray(z)

        lines = ogr.GetDriverByName('MEM').CreateDataSource('')
        contour = lines.CreateLayer('contour')
        contour.CreateField(ogr.FieldDefn('z', ogr.OFTReal))
        nodata = band.GetNoDataValue()
        gdal.ContourGenerate(band, interval, 0, [], int(nodata is not None), nodata or 0, contour, -1, 0)
        feedback.setProgress(40)

        clip = ogr.CreateGeometryFromWkt(extent.asWktPolygon())
        areas = {False: [], True: []}
        dropped = 0
        for f in contour:
            line = f.GetGeometryRef()
            is_index = abs(f['z'] / index - round(f['z'] / index)) < 1e-6
            half = widths[is_index] / 2
            points = line.GetPoints()
            # 閉じた等高線は、内側を線の幅と穴の最小幅だけ縮めて何も残らなければ省く
            if len(points) > 3 and points[0] == points[-1]:
                ring = ogr.Geometry(ogr.wkbLinearRing)
                for p in points:
                    ring.AddPoint_2D(p[0], p[1])
                polygon = ogr.Geometry(ogr.wkbPolygon)
                polygon.AddGeometry(ring)
                if polygon.Buffer(-(half + hole)).IsEmpty():
                    dropped += 1
                    continue
            areas[is_index].append(line.Buffer(half, 4))
        feedback.pushInfo(f'主曲線 {len(areas[False])} 本、計曲線 {len(areas[True])} 本、省いた小さな輪 {dropped} 本')
        feedback.setProgress(70)

        def union(geometries):
            collection = ogr.Geometry(ogr.wkbMultiPolygon)
            for g in geometries:
                for part in ([g.GetGeometryRef(i) for i in range(g.GetGeometryCount())] if g.GetGeometryType() == ogr.wkbMultiPolygon else [g]):
                    collection.AddGeometry(part)
            return collection.UnionCascaded().Intersection(clip)


        fields = QgsFields()
        fields.append(QgsField('kind', QMetaType.Type.QString))
        sink, dest_id = self.parameterAsSink(parameters, self.OUTPUT, context, fields, QgsWkbTypes.MultiPolygon, layer.crs())
        for kind, area in (('main', union(areas[False])), ('index', union(areas[True]))):
            if area.IsEmpty():
                continue
            feature = QgsFeature(fields)
            feature.setGeometry(QgsGeometry.fromWkt(ogr.ForceToMultiPolygon(area).ExportToWkt()))
            feature['kind'] = kind
            sink.addFeature(feature, QgsFeatureSink.FastInsert)
        return {self.OUTPUT: dest_id}
