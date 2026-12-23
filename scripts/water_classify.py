# SPDX-FileCopyrightText: 2026 Naoki IIMURA
# SPDX-License-Identifier: GPL-3.0-or-later

# 必要なモジュールのインポート
from qgis.PyQt.QtCore import QCoreApplication, QMetaType
from qgis.PyQt.QtGui import QColor
from qgis.core import (
    QgsCategorizedSymbolRenderer,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsEditorWidgetSetup,
    QgsFeature,
    QgsFeatureSink,
    QgsField,
    QgsFields,
    QgsFillSymbol,
    QgsGeometry,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingLayerPostProcessorInterface,
    QgsProcessingParameterBoolean,
    QgsProcessingParameterFeatureSink,
    QgsProcessingParameterFeatureSource,
    QgsProcessingParameterNumber,
    QgsProject,
    QgsRendererCategory,
    QgsSpatialIndex,
    QgsWkbTypes,
)

CLASSES = ['池', '川', '湖・海', '除外']
# 色分けの分類(表示名、塗りの色)。要確認は形から見た寄りで色を変える
STYLE = [
    ('池', '#4a90d9'),
    ('川', '#1f4fa0'),
    ('湖・海', '#7ec8c8'),
    ('要確認(池寄り)', '#f0a030'),
    ('要確認(川寄り)', '#d04040'),
    ('除外', '#c8c8c8'),
]
STYLE_EXPRESSION = """if("wa_class" = '要確認', '要確認(' || "guess" || '寄り)', "wa_class")"""
_POST_PROCESSORS = []  # 読み込みが終わるまで後処理のオブジェクトを消さないよう持っておく


class StylePostProcessor(QgsProcessingLayerPostProcessorInterface):
    """読み込んだレイヤに、分類ごとの色分けと wa_class の一覧選択をつける"""

    def postProcessLayer(self, layer, context, feedback):
        categories = []
        for label, color in STYLE:
            symbol = QgsFillSymbol.createSimple({
                'color': color, 'outline_color': QColor(color).darker(150).name(), 'outline_width': '0.2'})
            categories.append(QgsRendererCategory(label, symbol, label, label != '除外'))
        layer.setRenderer(QgsCategorizedSymbolRenderer(STYLE_EXPRESSION, categories))
        index = layer.fields().lookupField('wa_class')
        if index >= 0:
            values = [{c: c} for c in ['池', '川', '湖・海', '要確認', '除外']]
            layer.setEditorWidgetSetup(index, QgsEditorWidgetSetup('ValueMap', {'map': values}))
        project = context.project() or QgsProject.instance()
        node = project.layerTreeRoot().findLayer(layer.id())
        if node is not None:
            node.setCustomProperty('showFeatureCount', True)  # 地物の数を表示
        layer.triggerRepaint()


def parts(geometry):
    """マルチポリゴンを1つずつのポリゴンにする"""
    if geometry.isEmpty():
        return []
    return [g for g in geometry.asGeometryCollection()
            if g.type() == QgsWkbTypes.GeometryType.PolygonGeometry and g.area() > 0]


# クラス定義 (プロセシングフレームワークを継承)
class WaterClassifyAlgorithm(QgsProcessingAlgorithm):
    # パラメータに使用するID
    INPUT = 'INPUT'
    MERGE = 'MERGE'
    MIN_AREA = 'MIN_AREA'
    POND_MAX = 'POND_MAX'
    RIVER_MIN = 'RIVER_MIN'
    ASPECT = 'ASPECT'
    LAKE_AREA = 'LAKE_AREA'
    LAKE_MAX = 'LAKE_MAX'
    LAKE_TOUCH = 'LAKE_TOUCH'
    OUTPUT = 'OUTPUT'

    # 多言語対応
    def tr(self, string):
        return QCoreApplication.translate('Processing', string)

    # インスタンス生成
    def createInstance(self):
        return WaterClassifyAlgorithm()

    # モジュール名(ユニークID)の定義
    def name(self):
        return 'waterclassify'

    # ツールボックスに表示される名称の定義
    def displayName(self):
        return self.tr('水域の分類候補 (Water Classify)')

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
            '水域のポリゴン(基盤地図情報の WA、地理院ベクトルタイルの水域など)を、形から 池・川・湖・海・除外 の候補に分けます。'
            '分けた結果は候補なので、色分けを見ながら wa_class を手で直してください(属性テーブルやフォームで一覧から選べます)。<br><br>'
            '<b>【処理の流れ】</b><br>'
            '1. 「図郭の切れ目をつなぐ」がオンのとき、図郭・タイルの境目で切れた面をつなぎます。'
            '接している線がすべて経線か緯線に沿った直線のときだけつなぐので、川と湖のように岸の線で接している面は別のまま残ります。'
            '図郭の角などに残る 1 m² 未満のかけらは、接しているいちばん大きな面につなぎます。<br>'
            '2. 面ごとに面積と、細長さの指標 compactness(周長² ÷ 面積。円で 12.6、細長いほど大きい)を求めます。<br>'
            '3. 次の順に分類します。<br>'
            '　・面積が「除外する面積」以下 → 除外<br>'
            '　・面積が「湖・海の候補にする面積」以上で、compactness が「湖・海にする compactness の上限」未満 → 湖・海'
            '(大きくても細長い川の網は、このあとの条件で川になります)<br>'
            '　・compactness が「池にする上限」未満 → 池<br>'
            '　・compactness が「川にする下限」以上 → 川<br>'
            '　・そのあいだ → 要確認。外接する長方形の長辺 ÷ 短辺(aspect)が「川寄りにする縦横比」以上なら川寄り、それ未満なら池寄り(guess)として色を変えます。<br>'
            '4. 「湖・海に接する池・要確認を川にする」がオンのとき、湖・海に岸の線で接している池・要確認を川にします(湖に流れ込む川の河口など)。<br><br>'
            '<b>【出力】</b><br>'
            'wa_class(池・川・湖・海・要確認・除外)、guess(要確認の寄り)、reason(分類の理由)、area(面積 m²)、'
            'compactness、aspect、width(平均の幅 = 2 × 面積 ÷ 周長)。元の属性も残します(つないだ面はいちばん大きな面の属性)。<br><br>'
            '<b>【留意事項】</b><br>'
            '・しきい値の初期値は磐梯山の模型に合わせた値です。場所や模型の大きさで変わります。<br>'
            '・湖・海は大きな面に印をつけるだけです。川とつながった湖などは手で分けてください。<br>'
            '・川は、続けて「細い支流の除去」で細い支流を除けます。<br>'
            '・座標系は投影座標系(m)にしてください。'
        )

    # 入力パラメータの定義
    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterFeatureSource(
            self.INPUT, self.tr('水域のレイヤ'), [QgsProcessing.SourceType.TypeVectorPolygon]))
        self.addParameter(QgsProcessingParameterBoolean(
            self.MERGE, self.tr('図郭の切れ目をつなぐ'), defaultValue=True))
        self.addParameter(QgsProcessingParameterNumber(
            self.MIN_AREA, self.tr('除外する面積 (m²、この面積以下は除外)'),
            type=QgsProcessingParameterNumber.Type.Double, defaultValue=500, minValue=0))
        self.addParameter(QgsProcessingParameterNumber(
            self.POND_MAX, self.tr('池にする上限 (compactness がこれ未満は池)'),
            type=QgsProcessingParameterNumber.Type.Double, defaultValue=50, minValue=12.5))
        self.addParameter(QgsProcessingParameterNumber(
            self.RIVER_MIN, self.tr('川にする下限 (compactness がこれ以上は川)'),
            type=QgsProcessingParameterNumber.Type.Double, defaultValue=145, minValue=12.5))
        self.addParameter(QgsProcessingParameterNumber(
            self.ASPECT, self.tr('川寄りにする縦横比 (要確認のうち aspect がこれ以上は川寄り)'),
            type=QgsProcessingParameterNumber.Type.Double, defaultValue=4, minValue=1))
        self.addParameter(QgsProcessingParameterNumber(
            self.LAKE_AREA, self.tr('湖・海の候補にする面積 (m²)'),
            type=QgsProcessingParameterNumber.Type.Double, defaultValue=1000000, minValue=0))
        self.addParameter(QgsProcessingParameterNumber(
            self.LAKE_MAX, self.tr('湖・海にする compactness の上限 (大きな面でも、これ以上に細長いものは湖・海にしない)'),
            type=QgsProcessingParameterNumber.Type.Double, defaultValue=1000, minValue=12.5))
        self.addParameter(QgsProcessingParameterBoolean(
            self.LAKE_TOUCH, self.tr('湖・海に接する池・要確認を川にする'), defaultValue=True))
        self.addParameter(QgsProcessingParameterFeatureSink(
            self.OUTPUT, self.tr('分類した水域'), QgsProcessing.SourceType.TypeVectorPolygon))

    # 実際の処理
    def processAlgorithm(self, parameters, context, feedback):
        source = self.parameterAsSource(parameters, self.INPUT, context)
        if source is None:
            raise QgsProcessingException(self.invalidSourceError(parameters, self.INPUT))
        if source.sourceCrs().isGeographic():
            raise QgsProcessingException(self.tr('座標系が緯度経度です。投影座標系(m)に変換してから実行してください。'))
        merge = self.parameterAsBoolean(parameters, self.MERGE, context)
        min_area = self.parameterAsDouble(parameters, self.MIN_AREA, context)
        pond_max = self.parameterAsDouble(parameters, self.POND_MAX, context)
        river_min = self.parameterAsDouble(parameters, self.RIVER_MIN, context)
        aspect_min = self.parameterAsDouble(parameters, self.ASPECT, context)
        lake_area = self.parameterAsDouble(parameters, self.LAKE_AREA, context)
        lake_max = self.parameterAsDouble(parameters, self.LAKE_MAX, context)
        lake_touch = self.parameterAsBoolean(parameters, self.LAKE_TOUCH, context)
        if river_min < pond_max:
            raise QgsProcessingException(self.tr('「川にする下限」は「池にする上限」以上にしてください。'))

        items = []
        for f in source.getFeatures():
            g = f.geometry()
            if g.isEmpty():
                continue
            g = g.makeValid()
            for p in parts(g):
                items.append((p, f.attributes()))
        feedback.pushInfo(self.tr(f'入力の面 {len(items)} 個'))

        if merge:
            items = self.merge_seams(items, source.sourceCrs(), context, feedback)
            feedback.pushInfo(self.tr(f'図郭の切れ目をつないで {len(items)} 個'))

        fields = QgsFields(source.fields())
        new_fields = [
            ('wa_class', QMetaType.Type.QString), ('guess', QMetaType.Type.QString),
            ('reason', QMetaType.Type.QString), ('area', QMetaType.Type.Double),
            ('compactness', QMetaType.Type.Double), ('aspect', QMetaType.Type.Double),
            ('width', QMetaType.Type.Double),
        ]
        # 追加する欄と同じ名前の欄、gpkg の fid(つないだ面で重なる)は除く
        for name in [n for n in fields.names() if n in dict(new_fields) or n.lower() == 'fid']:
            fields.remove(fields.lookupField(name))
        source_names = source.fields().names()
        keep_src = [source_names.index(n) for n in fields.names()]
        for name, kind in new_fields:
            fields.append(QgsField(name, kind))

        sink, dest_id = self.parameterAsSink(
            parameters, self.OUTPUT, context, fields, QgsWkbTypes.Type.MultiPolygon, source.sourceCrs())
        if sink is None:
            raise QgsProcessingException(self.invalidSinkError(parameters, self.OUTPUT))

        rows = []
        for g, attributes in items:
            if feedback.isCanceled():
                break
            area = g.area()
            perimeter = g.length()
            compactness = perimeter * perimeter / area
            box = g.orientedMinimumBoundingBox()
            aspect = max(box[3], box[4]) / max(min(box[3], box[4]), 1e-9)
            guess = '川' if aspect >= aspect_min else '池'
            if area <= min_area:
                cls, reason = '除外', f'面積 {area:.0f} m² ≤ {min_area:g}'
            elif area >= lake_area and compactness < lake_max:
                cls, reason = '湖・海', f'面積 {area:.0f} m² ≥ {lake_area:g}、compactness {compactness:.0f} < {lake_max:g}'
            elif compactness < pond_max:
                cls, reason = '池', f'compactness {compactness:.0f} < {pond_max:g}'
            elif compactness >= river_min:
                cls, reason = '川', f'compactness {compactness:.0f} ≥ {river_min:g}'
            else:
                cls = '要確認'
                reason = (f'compactness {compactness:.0f}、aspect {aspect:.1f}'
                          f'{" ≥ " if guess == "川" else " < "}{aspect_min:g}')
            rows.append([g, attributes, cls, guess, reason, area, compactness, aspect, 2 * area / perimeter])
        feedback.setProgress(70)

        if lake_touch:
            # 湖・海に岸の線で接している池・要確認は、湖に流れ込む(流れ出る)川の一部とみなす
            lakes = [r[0] for r in rows if r[2] == '湖・海']
            index = QgsSpatialIndex()
            for i, g in enumerate(lakes):
                index.addFeature(i, g.boundingBox())
            for r in rows:
                if r[2] not in ('池', '要確認'):
                    continue
                box = r[0].boundingBox()
                box.grow(0.1)
                if any(lakes[i].distance(r[0]) < 0.05 for i in index.intersects(box)):
                    r[4] = f'湖・海に接する({r[4]})'
                    r[2] = '川'
        feedback.setProgress(80)

        counts = {}
        for g, attributes, cls, guess, reason, area, compactness, aspect, width in rows:
            counts[cls] = counts.get(cls, 0) + 1
            f = QgsFeature(fields)
            f.setGeometry(QgsGeometry(g))
            f.setAttributes([attributes[i] for i in keep_src] + [
                cls, guess if cls == '要確認' else None, reason, round(area, 1),
                round(compactness, 1), round(aspect, 2), round(width, 2)])
            sink.addFeature(f, QgsFeatureSink.Flag.FastInsert)

        order = ['池', '川', '湖・海', '要確認', '除外']
        feedback.pushInfo(self.tr('分類: ' + '、'.join(f'{c} {counts.get(c, 0)} 個' for c in order)))
        if context.willLoadLayerOnCompletion(dest_id):
            post = StylePostProcessor()
            _POST_PROCESSORS.append(post)
            context.layerToLoadOnCompletionDetails(dest_id).setPostProcessor(post)
        return {self.OUTPUT: dest_id}

    def merge_seams(self, items, crs, context, feedback):
        """図郭・タイルの境目で切れた面をつなぐ。

        境目は経線か緯線に沿った直線なので、接している線を緯度経度にしたとき、
        すべて東西か南北にまっすぐなときだけつなぐ。岸の線で接している面(川と湖など)はつながない。"""
        transform = QgsCoordinateTransform(crs, QgsCoordinateReferenceSystem('EPSG:4326'), context.transformContext())
        geometries = [g for g, _ in items]
        index = QgsSpatialIndex()
        for i, g in enumerate(geometries):
            index.addFeature(i, g.boundingBox())
        boundaries = [QgsGeometry(g.constGet().boundary()).buffer(0.02, 1) for g in geometries]
        parent = list(range(len(items)))

        def root(i):
            while parent[i] != i:
                parent[i] = parent[parent[i]]
                i = parent[i]
            return i

        total = len(items) or 1
        for i, g in enumerate(geometries):
            if feedback.isCanceled():
                break
            feedback.setProgress(40 * i / total)
            box = g.boundingBox()
            box.grow(0.05)
            for j in index.intersects(box):
                if j <= i or root(i) == root(j):
                    continue
                shared = boundaries[i].intersection(boundaries[j])
                if shared.isEmpty():
                    continue
                pieces = shared.asGeometryCollection() if shared.isMultipart() else [shared]
                lines = []
                for p in pieces:
                    b = p.boundingBox()
                    if max(b.width(), b.height()) < 0.5:
                        continue  # 角で触れているだけのもの
                    q = QgsGeometry(p)
                    q.transform(transform)
                    lines.append(q.boundingBox())
                # 太らせた幅(4 cm)が緯度経度で 4e-7 度ほどなので、短い辺が 1e-6 度(約 10 cm)未満なら経線・緯線に沿った直線
                if lines and all(min(b.width(), b.height()) < 1e-6 for b in lines):
                    parent[root(j)] = root(i)

        # 図郭の角などに残る、面積が 1 m² 未満のかけらは、接しているいちばん大きな面につなぐ
        for i, g in enumerate(geometries):
            if g.area() >= 1:
                continue
            box = g.boundingBox()
            box.grow(0.05)
            near = [j for j in index.intersects(box) if j != i and geometries[j].distance(g) < 0.05]
            if near:
                j = max(near, key=lambda k: geometries[k].area())
                parent[root(i)] = root(j)

        groups = {}
        for i in range(len(items)):
            groups.setdefault(root(i), []).append(i)
        merged = []
        for members in groups.values():
            attributes = items[max(members, key=lambda k: geometries[k].area())][1]  # いちばん大きな面の属性
            if len(members) == 1:
                merged.append((geometries[members[0]], attributes))
                continue
            # 境目には 1 mm ほどのすき間があることがあるので、1 cm 太らせてつないでから戻す
            union = QgsGeometry.unaryUnion([geometries[i].buffer(0.01, 1) for i in members]).buffer(-0.01, 1)
            for part in parts(union):
                if part.area() >= 0.01:  # 戻すときにできる面積のないかけらは捨てる
                    merged.append((part, attributes))
        return merged
