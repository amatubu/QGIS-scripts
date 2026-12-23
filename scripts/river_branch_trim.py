# SPDX-FileCopyrightText: 2026 Naoki IIMURA
# SPDX-License-Identifier: GPL-3.0-or-later

# 必要なモジュールのインポート
from qgis.PyQt.QtCore import QCoreApplication, QMetaType
from qgis.core import (
    QgsFeature,
    QgsFeatureSink,
    QgsField,
    QgsFields,
    QgsGeometry,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterFeatureSink,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterNumber,
    QgsSpatialIndex,
    QgsWkbTypes,
)


def parts(geometry):
    """マルチポリゴンを1つずつのポリゴンにする"""
    if geometry.isEmpty():
        return []
    return [g for g in geometry.asGeometryCollection()
            if g.type() == QgsWkbTypes.GeometryType.PolygonGeometry and g.area() > 0]


# クラス定義 (プロセシングフレームワークを継承)
class RiverBranchTrimAlgorithm(QgsProcessingAlgorithm):
    # パラメータに使用するID
    INPUT = 'INPUT'
    SHRINK = 'SHRINK'
    GROW = 'GROW'
    MIN_AREA = 'MIN_AREA'
    RESTORE = 'RESTORE'
    OUTPUT = 'OUTPUT'
    REMOVED = 'REMOVED'

    # 多言語対応
    def tr(self, string):
        return QCoreApplication.translate('Processing', string)

    # インスタンス生成
    def createInstance(self):
        return RiverBranchTrimAlgorithm()

    # モジュール名(ユニークID)の定義
    def name(self):
        return 'riverbranchtrim'

    # ツールボックスに表示される名称の定義
    def displayName(self):
        return self.tr('細い支流の除去 (River Branch Trim)')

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
            '川のポリゴンから、細い上流の支流や水路を取り除きます。岸の線は元のデータのまま残します。<br><br>'
            '<b>【処理の流れ】</b><br>'
            '1. 川をすべてつなぎ、中州の穴を埋めた形を「縮める幅」だけ縮めます。縮める幅の2倍より細いところが消えます。<br>'
            '2. 残った形を「広げる幅」だけ広げた型で、元の川(中州の穴はそのまま)を切り抜きます。<br>'
            '3. 切り抜いた結果のうち「残す最小の面積」より小さい断片(支流の太いところが島のように残ったもの)を除きます。<br>'
            '4. 除いた部分を、つながった塊ごとに調べます。残した川に2か所以上で接している塊は、'
            '本流が細くなって途切れたところとみなして戻します(「途切れを戻す」)。1か所でしか接していない塊は支流として除きます。<br><br>'
            '<b>【出力】</b><br>'
            '・残した川: 残した部分と戻した部分を合わせたポリゴン(つながった塊ごと)。<br>'
            '・除いた部分: 除いた・戻した塊。status が「除いた」か「戻した」、contacts は残した川に接している箇所の数、area は面積、'
            'length はおおよその長さ(周長の半分)、width は平均の幅(面積 ÷ length)です。'
            '戻すべき支流は、この中から選んで残した川に足してください。<br><br>'
            '<b>【留意事項】</b><br>'
            '・広げる幅は縮める幅より大きくします。差の分だけ、残した川に支流の付け根が残ります。<br>'
            '・湖など、川として扱わない面は入力に含めないでください。<br>'
            '・2か所以上で接していても、2本の川をつなぐ長い水路のように戻さなくてよい塊もあります。'
            '「戻した」塊は length・width を見て確かめ、要らないものは残した川から除いてください。'
        )

    # ツールの概要(ツールチップとして表示される)
    def shortDescription(self):
        return self.tr('川のポリゴンから細い支流を取り除き、本流の途切れを元のデータから戻します')

    # ツール実行画面の初期化(入力パラメータの指定)
    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource(
            self.INPUT, self.tr('川のポリゴン'), [QgsProcessing.SourceType.TypeVectorPolygon]))
        self.addParameter(QgsProcessingParameterNumber(
            self.SHRINK, self.tr('縮める幅 (m)'), QgsProcessingParameterNumber.Type.Double, 3.0, minValue=0.01))
        self.addParameter(QgsProcessingParameterNumber(
            self.GROW, self.tr('広げる幅 (m)'), QgsProcessingParameterNumber.Type.Double, 10.0, minValue=0.01))
        self.addParameter(QgsProcessingParameterNumber(
            self.MIN_AREA, self.tr('残す最小の面積 (m²)'), QgsProcessingParameterNumber.Type.Double, 2000.0, minValue=0))
        self.addParameter(QgsProcessingParameterBoolean(self.RESTORE, self.tr('途切れを戻す'), True))
        self.addParameter(QgsProcessingParameterFeatureSink(
            self.OUTPUT, self.tr('残した川'), QgsProcessing.SourceType.TypeVectorPolygon))
        self.addParameter(QgsProcessingParameterFeatureSink(
            self.REMOVED, self.tr('除いた部分'), QgsProcessing.SourceType.TypeVectorPolygon, optional=True))

    # 処理アルゴリズムの定義
    def processAlgorithm(self, parameters, context, feedback):
        source = self.parameterAsSource(parameters, self.INPUT, context)
        shrink = self.parameterAsDouble(parameters, self.SHRINK, context)
        grow = self.parameterAsDouble(parameters, self.GROW, context)
        min_area = self.parameterAsDouble(parameters, self.MIN_AREA, context)
        restore = self.parameterAsBool(parameters, self.RESTORE, context)
        if grow <= shrink:
            raise QgsProcessingException('広げる幅は縮める幅より大きくしてください。')
        if source.sourceCrs().isGeographic():
            raise QgsProcessingException('メートル単位の座標系(平面直角座標系など)のレイヤにしてください。')

        # 1. 川をつなぎ、穴を埋めて縮める
        feedback.setProgressText('川をつないでいます')
        geometries = [f.geometry() for f in source.getFeatures() if f.hasGeometry()]
        river = QgsGeometry.unaryUnion(geometries).makeValid()
        filled = QgsGeometry.unaryUnion([QgsGeometry.fromPolygonXY([p.asPolygon()[0]]) for p in parts(river)])
        feedback.setProgress(20)
        feedback.setProgressText('細いところを消しています')
        core = filled.buffer(-shrink, 8)
        mask = core.buffer(grow, 8)
        feedback.setProgress(40)

        # 2・3. 元の川を型で切り抜き、小さい断片を除く
        kept = [p for p in parts(river.intersection(mask)) if p.area() >= min_area]
        kept_union = QgsGeometry.unaryUnion(kept) if kept else QgsGeometry()
        feedback.setProgress(60)

        # 4. 除いた塊ごとに、残した川に接している箇所を数える
        feedback.setProgressText('除いた部分を調べています')
        removed = parts(river.difference(kept_union)) if kept else parts(river)
        index = QgsSpatialIndex()
        for i, p in enumerate(kept):
            index.addFeature(i, p.boundingBox())
        pieces = []
        for n, piece in enumerate(removed):
            if feedback.isCanceled():
                break
            touch = piece.buffer(0.05, 2)
            contacts = 0
            for i in index.intersects(touch.boundingBox()):
                contact = touch.intersection(kept[i])
                contacts += len([c for c in parts(contact) if c.area() > 0.01])
            status = '戻した' if restore and contacts >= 2 else '除いた'
            pieces.append((piece, contacts, status))
            feedback.setProgress(60 + 30 * (n + 1) / max(len(removed), 1))

        restored = [p for p, _, s in pieces if s == '戻した']
        result = QgsGeometry.unaryUnion(kept + restored) if kept or restored else QgsGeometry()

        # 出力
        fields = QgsFields()
        fields.append(QgsField('area', QMetaType.Type.Double))
        sink, dest = self.parameterAsSink(parameters, self.OUTPUT, context, fields,
                                          QgsWkbTypes.Type.MultiPolygon, source.sourceCrs())
        out_parts = parts(result)
        for p in out_parts:
            f = QgsFeature(fields)
            p.convertToMultiType()
            f.setGeometry(p)
            f.setAttributes([p.area()])
            sink.addFeature(f, QgsFeatureSink.Flag.FastInsert)
        results = {self.OUTPUT: dest}

        removed_fields = QgsFields()
        removed_fields.append(QgsField('status', QMetaType.Type.QString))
        removed_fields.append(QgsField('contacts', QMetaType.Type.Int))
        removed_fields.append(QgsField('area', QMetaType.Type.Double))
        removed_fields.append(QgsField('length', QMetaType.Type.Double))
        removed_fields.append(QgsField('width', QMetaType.Type.Double))
        removed_sink, removed_dest = self.parameterAsSink(parameters, self.REMOVED, context, removed_fields,
                                                          QgsWkbTypes.Type.MultiPolygon, source.sourceCrs())
        if removed_sink is not None:
            for p, contacts, status in pieces:
                f = QgsFeature(removed_fields)
                p.convertToMultiType()
                f.setGeometry(p)
                length = p.length() / 2  # 細長い塊のおおよその長さ(周長の半分)
                f.setAttributes([status, contacts, p.area(), length, p.area() / length if length else 0])
                removed_sink.addFeature(f, QgsFeatureSink.Flag.FastInsert)
            results[self.REMOVED] = removed_dest

        n_restored = len(restored)
        feedback.pushInfo(f'残した川 {len(out_parts)} 個(面積 {result.area() / 1e6:.3f} km²)、'
                          f'除いた塊 {len(pieces) - n_restored} 個(面積 {sum(p.area() for p, _, s in pieces if s == "除いた") / 1e6:.3f} km²)、'
                          f'戻した塊 {n_restored} 個(面積 {sum(p.area() for p in restored) / 1e6:.3f} km²)')
        return results
