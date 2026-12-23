# SPDX-FileCopyrightText: 2026 Naoki IIMURA
# SPDX-License-Identifier: GPL-3.0-or-later

# 必要なモジュールのインポート
import os
import warnings
from qgis.PyQt.QtCore import QCoreApplication, QMetaType
from qgis.PyQt.QtGui import QColor
from qgis.core import (
    QgsApplication,
    QgsCategorizedSymbolRenderer,
    QgsCoordinateReferenceSystem,
    QgsCoordinateTransform,
    QgsExpression,
    QgsExpressionContext,
    QgsExpressionContextUtils,
    QgsFeature,
    QgsField,
    QgsFields,
    QgsFillSymbol,
    QgsLayerTree,
    QgsGeometry,
    QgsLineSymbol,
    QgsMarkerSymbol,
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingContext,
    QgsProcessingException,
    QgsProcessingLayerPostProcessorInterface,
    QgsProcessingMultiStepFeedback,
    QgsProcessingParameterCrs,
    QgsProcessingParameterEnum,
    QgsProcessingParameterExtent,
    QgsProcessingParameterFolderDestination,
    QgsProject,
    QgsRendererCategory,
    QgsSpatialIndex,
    QgsVectorFileWriter,
    QgsVectorLayer,
    QgsWkbTypes,
)
import processing

# 地理院ベクトルタイル(地理院地図Vector)の ZL16 を使う。ZL17 の詳しいデータも ZL16 のタイルに入っている
ZOOM = 16

# 書き出すレイヤ: (キー, 表示名, タイルのレイヤ(複数はカンマ区切り), 既定で書き出すか)
LAYERS = [
    ('road', '道路', 'road', True),
    ('river', '河川', 'river', True),
    ('waterarea', '水域', 'waterarea', True),
    ('railway', '鉄道', 'railway', True),
    ('contour', '等高線', 'contour', False),
    ('depth', '等深線', 'contour', False),
    ('structurel', '水部構造物(線)', 'structurel', True),
    ('structurea', '水部構造物(面)', 'structurea', True),
    ('elevation', '標高点', 'elevation,symbol', False),
    ('sounding', '水深', 'elevation', False),
]


def codes(*values):
    return '"ftCode" IN (' + ', '.join(str(v) for v in values) + ')'


def code_range(first, last):
    return codes(*range(first, last + 1))


# 分類: レイヤごとに (分類名, 式, 色, 太さ(mm), 既定で使うか)。上から順に最初に当てはまった分類になる。
# 当てはまらない地物(道路縁 22xx、道路構造線 24xx、鉄道 8201 など)は書き出さない
CLASSES = {
    'road': [
        # 2500 レベル(orgGILvl 2500)の道路は 2万5千レベルにない道路を補うもの(重なりはつなぎ目だけ)なので区別しない
        ('通常部', codes(2701), '#d08000', 0.6, True),
        ('橋・高架', codes(2703), '#e03000', 0.8, True),
        ('トンネル', codes(2704), '#909090', 0.6, False),
        ('雪覆い', codes(2702), '#8080ff', 0.6, False),
        ('庭園路', code_range(2711, 2714), '#40a040', 0.4, False),
        ('徒歩道', code_range(2721, 2724), '#a06030', 0.4, False),
        ('石段', code_range(2731, 2734), '#804080', 0.4, False),
    ],
    'river': [
        ('河川中心線', codes(5301), '#2060ff', 0.6, True),
        ('人工水路', codes(5321), '#00a0e0', 0.5, True),
        ('枯れ川', codes(5302), '#a0b8e0', 0.4, False),
        ('人工水路(地下)', codes(5322), '#8080a0', 0.4, False),
        ('水涯線', code_range(5201, 5203), '#00c0c0', 0.3, False),
    ],
    'waterarea': [
        ('水域', codes(5000), '#80b0ff', 0.2, True),
    ],
    'railway': [
        # 2802 遮蔽は跨線橋や道路の高架の下の部分。2801 と同じに扱う
        ('普通鉄道', codes(2801, 2802, 2803, 2805), '#202020', 0.8, True),
        ('普通鉄道 トンネル', codes(2804), '#909090', 0.6, True),
        ('普通鉄道 運休中', codes(2806), '#c0c0c0', 0.6, False),
        ('特殊鉄道', code_range(2811, 2816), '#8040c0', 0.7, True),
        ('索道', code_range(2821, 2826), '#c03030', 0.6, True),
        ('路面', code_range(2831, 2836), '#40a0a0', 0.7, True),
        ('側線', code_range(2841, 2846), '#606060', 0.4, False),
        ('鉄道(種類なし 8201)', codes(8201), '#ff00ff', 0.4, False),
    ],
    'contour': [
        ('崖部', codes(7353), '#603020', 0.4, True),
        ('計曲線', codes(7351, 7352) + ' AND "alti" % 50 = 0', '#a05020', 0.5, True),
        ('主曲線', codes(7351, 7352) + ' AND "alti" % 10 = 0', '#c08060', 0.25, True),
        ('補助曲線', codes(7351, 7352), '#d0a080', 0.2, True),
    ],
    'depth': [
        ('等深線 崖部', codes(7373), '#203060', 0.4, True),
        ('等深線', codes(7371, 7372), '#4060c0', 0.3, True),
    ],
    'structurel': [
        ('ダム', codes(5501), '#ff8000', 0.8, True),
        ('せき', codes(5514), '#ffc000', 0.6, True),
        ('水門', codes(5515), '#c06000', 0.6, False),
        ('桟橋', codes(5511), '#806040', 0.5, False),
        ('透過水制', codes(5532), '#a0a040', 0.4, False),
        ('河川トンネル口', codes(5551), '#404040', 0.6, False),
    ],
    'structurea': [
        ('ダム(面)', codes(5401), '#ff8000', 0.3, True),
        ('桟橋(面)', codes(5411), '#806040', 0.3, False),
    ],
    # 点は太さの代わりに記号の大きさ(mm)
    'elevation': [
        ('標高点', codes(7201), '#a05020', 1.6, True),
        ('三角点', codes(7102), '#202020', 2.4, True),
        ('電子基準点', codes(7101), '#c03030', 2.4, True),
        ('水準点', codes(7103), '#404080', 2.0, True),
        ('水面標高', codes(7701), '#2060ff', 1.6, False),
    ],
    'sounding': [
        ('水深', codes(7711), '#4060c0', 1.4, True),
    ],
}

# ftCode ごとに色分けするレイヤ(ダウンロードしたものも同じ)。道路中心線は rdCtg ごとにも分ける
CODE_STYLE = {
    'road': 'to_string("ftCode")'
            ' || if("ftCode" IN (2701, 2703), \' \' || coalesce(to_string("rdCtg"), \'-\'), \'\')',
    'river': 'to_string("ftCode")',
    'railway': 'to_string("ftCode")',
}
# 道路中心線(2701・2703)は道路の種類 rdCtg ごとにも分ける: (名前, 色, 太さ)。値は地理院の「地物等の属性一覧」による
RDCTG = {
    0: ('国道', '#d03030', 0.8),
    1: ('都道府県道', '#30a030', 0.7),
    2: ('市区町村道', '#d08000', 0.5),
    3: ('高速自動車国道等', '#2060d0', 1.0),
    5: ('その他', '#a07050', 0.4),
    6: ('不明', '#909090', 0.4),
}
# 名前は地理院の「データ仕様」による。仕様にないコードは名前なしで表示する
CODE_NAMES = {
    2201: '道路縁 通常部', 2203: '道路縁 橋・高架', 2204: '道路縁 通常部', 2221: '道路縁 庭園路',
    2223: '道路縁 庭園路 橋・高架', 2224: '道路縁 庭園路', 2241: '道路縁 通常部', 2243: '道路縁 橋・高架',
    2244: '道路縁 通常部', 2251: '道路縁 庭園路',
    2401: '道路構造線 トンネル内の道路', 2411: '道路構造線 分離帯', 2424: '道路構造線 トンネル内の道路',
    2701: '道路中心線 通常部', 2702: '道路中心線 雪覆い', 2703: '道路中心線 橋・高架', 2704: '道路中心線 トンネル',
    2711: '庭園路 通常部', 2712: '庭園路 雪覆い', 2713: '庭園路 橋・高架', 2714: '庭園路 トンネル',
    2721: '徒歩道 通常部', 2722: '徒歩道 雪覆い', 2723: '徒歩道 橋・高架', 2724: '徒歩道 トンネル',
    2731: '石段 通常部', 2732: '石段 雪覆い', 2733: '石段 橋・高架', 2734: '石段 トンネル',
    5201: '水涯線 通常部', 5202: '水涯線 岩等に接する部分', 5203: '水涯線 堤防等に接する部分',
    5301: '河川中心線 通常部', 5302: '河川中心線 枯れ川部', 5321: '人工水路(空間)', 5322: '人工水路(地下)',
    2801: '普通鉄道 通常部', 2803: '普通鉄道 橋・高架', 2802: '普通鉄道 遮蔽', 2804: '普通鉄道 トンネル',
    2806: '普通鉄道 運休中', 2811: '特殊鉄道 通常部', 2813: '特殊鉄道 橋・高架',
    2814: '特殊鉄道 トンネル', 2821: '索道', 2831: '路面', 2841: '側線 通常部', 2843: '側線 橋・高架',
    8201: '鉄道(路線ごとの中心線)',
}
# レイヤパネルでの並び(点 → 線 → 面)
ORDER = ['elevation', 'sounding', 'railway', 'road', 'structurel', 'river', 'contour', 'depth', 'structurea', 'waterarea']
DOWNLOAD_DIR = 'gsivt_download'
# レイヤを読み込んだあとにグループへ移す処理(読み込みが終わるまで参照を持っておく)
_POST_PROCESSORS = []

LAYER_NAMES = {key: name for key, name, _, _ in LAYERS}
# 「追加で使う分類」の選択肢: 既定で使わない分類
EXTRA = [(key, c[0]) for key, _, _, _ in LAYERS for c in CLASSES[key] if not c[4]]


def make_symbol(geometry_type, color, width):
    """点は width を記号の大きさ、線は線の太さ、面は縁の太さ(mm)にする"""
    if geometry_type == QgsWkbTypes.GeometryType.PointGeometry:
        return QgsMarkerSymbol.createSimple({'color': color, 'size': str(width), 'outline_color': '#ffffff',
                                             'outline_width': '0.2'})
    if geometry_type == QgsWkbTypes.GeometryType.PolygonGeometry:
        return QgsFillSymbol.createSimple({'color': color, 'outline_color': QColor(color).darker(150).name(),
                                           'outline_width': str(width)})
    return QgsLineSymbol.createSimple({'color': color, 'width': str(width), 'capstyle': 'round'})


def save_style(layer, name, description):
    """gpkg に既定のスタイルとして保存し、エラーメッセージを返す(QGIS 4 の V2 がまだないので旧版を使う)"""
    with warnings.catch_warnings():
        warnings.simplefilter('ignore', DeprecationWarning)
        return layer.saveStyleToDatabase(name, description, True, '')


class GroupPostProcessor(QgsProcessingLayerPostProcessorInterface):
    """読み込んだレイヤをグループ(とサブグループ)へ移し、表示・非表示を設定する。
    前に読み込んだ同じ名前のレイヤは取り除く(ファイルは上書きされている)"""
    ranks = {}

    def __init__(self, group, subgroup, rank, visible):
        super().__init__()
        self.group, self.subgroup, self.rank, self.visible = group, subgroup, rank, visible

    def postProcessLayer(self, layer, context, feedback):
        layer.loadDefaultStyle()  # gpkg に保存したスタイル
        layer.triggerRepaint()
        project = context.project() or QgsProject.instance()
        root = project.layerTreeRoot()
        node = root.findLayer(layer.id())
        if node is None:
            return
        group = next((g for g in root.children() if QgsLayerTree.isGroup(g) and g.name() == self.group), None)
        if group is None:
            group = root.insertGroup(0, self.group)
        target = group
        if self.subgroup:
            target = next((g for g in group.children() if QgsLayerTree.isGroup(g) and g.name() == self.subgroup), None)
            if target is None:
                target = group.addGroup(self.subgroup)
                target.setItemVisibilityChecked(False)
                target.setExpanded(False)
        for old in [c for c in target.children() if QgsLayerTree.isLayer(c) and c.name() == layer.name()
                    and c.layerId() != layer.id()]:
            project.removeMapLayer(old.layerId())
        GroupPostProcessor.ranks[layer.id()] = self.rank
        position = sum(1 for c in target.children() if QgsLayerTree.isLayer(c)
                       and GroupPostProcessor.ranks.get(c.layerId(), -1) < self.rank)
        clone = node.clone()
        clone.setItemVisibilityChecked(self.visible)
        clone.setCustomProperty('showFeatureCount', True)  # 地物の数を表示
        target.insertChildNode(position, clone)
        node.parent().removeChildNode(node)


# クラス定義 (プロセシングフレームワークを継承)
class GsiVtLayersAlgorithm(QgsProcessingAlgorithm):
    # パラメータに使用するID
    EXTENT = 'EXTENT'
    LAYERS = 'LAYERS'
    EXTRA = 'EXTRA'
    CRS = 'CRS'
    OUTPUT = 'OUTPUT'

    # 多言語対応
    def tr(self, string):
        return QCoreApplication.translate('Processing', string)

    # インスタンス生成
    def createInstance(self):
        return GsiVtLayersAlgorithm()

    # モジュール名(ユニークID)の定義
    def name(self):
        return 'gsivtlayers'

    # ツールボックスに表示される名称の定義
    def displayName(self):
        return self.tr('地理院ベクトルタイルの分類読み込み (GSI VT Layers)')

    # ツールが属するグループの名称
    def group(self):
        return self.tr('Custom Polygon Tools')

    # ツールが属するグループのID
    def groupId(self):
        return 'custompolygontools'

    # ツールの説明(ツール実行時、右側に表示されるヘルプ)
    def shortHelpString(self):
        table = '<br>'.join(
            f'{name}: ' + '、'.join(c[0] + ('' if c[4] else '(追加)') for c in CLASSES[key])
            for key, name, _, _ in LAYERS)
        return self.tr(
            '<b>【概要】</b><br>'
            '指定した範囲の地理院ベクトルタイル(ズームレベル16)を GSI Vector Tiles Downloader プラグインでダウンロードし、'
            '使う分類の地物だけを残して、レイヤごとに gsivt_<レイヤ>.gpkg に書き出します。'
            '地物には分類名の欄 class がつきます。道路・河川・鉄道は ftCode ごと、ほかは分類ごとに色分けしたスタイルを gpkg に保存し、'
            'プロジェクトの「地理院ベクトルタイル (出力フォルダ名)」グループに、地物の数を表示して読み込みます。<br>'
            'ダウンロードしたそのもの(<レイヤ>_z16.gpkg)は出力フォルダの gsivt_download に残し、'
            'グループの中の「ダウンロードしたもの」に非表示で読み込みます。道路・河川・鉄道は ftCode ごとに色分けし、'
            '既定で使わないコード(道路縁など)のチェックを外してあります。'
            'もう一度実行すると、グループの中の同じ名前のレイヤを読み込みなおします。<br><br>'
            '<b>【分類】</b><br>'
            f'{table}<br>'
            '(追加)の分類は「追加で使う分類」で選んだときだけ書き出します。'
            'どの分類にも当てはまらない地物(道路縁 22xx、道路構造線 24xx、送電線 8202 など)は書き出しません。'
            '書き出さなかった地物のコードと数はログに出します。<br><br>'
            '<b>【留意事項】</b><br>'
            '・GSI Vector Tiles Downloader プラグインが必要です。<br>'
            '・道路中心線(2701・2703)は rdCtg(0 国道、1 都道府県道、2 市区町村道、3 高速自動車国道等、5 その他、6 不明)ごとにも色分けします。<br>'
            '・道路の 2500 レベル(orgGILvl 2500)のデータは、2万5千レベルにない道路(新しく開通した道路など)を補うもので、'
            '2万5千レベルの道路とはつなぎ目でしか重ならないので、区別せずに使います。<br>'
            '・鉄道は軌道の中心線(28xx)で、普通鉄道・特殊鉄道・索道などを区別でき、複線は線路ごとの線です。'
            '「鉄道(種類なし 8201)」は路線ごとの中心線(複線も 1 本、路線コード rtCode つき)で、28xx と重なるので既定では書き出しません。<br>'
            '・標高点のファイルには、標高点(elevation)と三角点・電子基準点・水準点(symbol)をまとめます。標高は alti、水深・水面標高は altiDpth の欄です。<br>'
            '・等高線は、標高が 50 m の倍数を計曲線、10 m の倍数を主曲線、それ以外を補助曲線にします。数値部(7352)は線の一部なので含めます。<br>'
            '・水域などの面は、タイル・図郭・2500/25000 レベルの境目(東西か南北にまっすぐな線)で切れているものをつなぎます。'
            '水域は川・海・湖が同じコードですが、河口などほかの線で接している面はつなぎません。'
            '線はタイルの境目で切れたままです。範囲にかかる地物は範囲の外まで残します(切り抜きは一括処理で行います)。<br>'
            '・同じ名前のファイルは上書きします。QGIS で開いているときは、レイヤを外してから実行してください。'
        )

    # ツールの概要(ツールチップとして表示される)
    def shortDescription(self):
        return self.tr('地理院ベクトルタイルをダウンロードし、使う分類だけをレイヤごとに色分けして読み込みます')

    # ツール実行画面の初期化(入力パラメータの指定)
    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterExtent(self.EXTENT, self.tr('範囲')))
        self.addParameter(QgsProcessingParameterEnum(
            self.LAYERS, self.tr('書き出すレイヤ'),
            options=[name for _, name, _, _ in LAYERS], allowMultiple=True,
            defaultValue=[i for i, layer in enumerate(LAYERS) if layer[3]]))
        self.addParameter(QgsProcessingParameterEnum(
            self.EXTRA, self.tr('追加で使う分類'),
            options=[f'{LAYER_NAMES[key]}: {name}' for key, name in EXTRA],
            allowMultiple=True, optional=True, defaultValue=[]))
        self.addParameter(QgsProcessingParameterCrs(self.CRS, self.tr('座標系'), defaultValue='ProjectCrs'))
        self.addParameter(QgsProcessingParameterFolderDestination(self.OUTPUT, self.tr('出力フォルダ')))

    # 処理アルゴリズムの定義
    def processAlgorithm(self, parameters, context, feedback):
        if QgsApplication.processingRegistry().algorithmById('gsivtdl:gsi_vt_downloader') is None:
            raise QgsProcessingException('GSI Vector Tiles Downloader プラグインをインストールして有効にしてください。')

        keys = [LAYERS[i][0] for i in self.parameterAsEnums(parameters, self.LAYERS, context)]
        if not keys:
            raise QgsProcessingException('書き出すレイヤを選んでください。')
        extra = {EXTRA[i] for i in self.parameterAsEnums(parameters, self.EXTRA, context)}
        crs = self.parameterAsCrs(parameters, self.CRS, context)
        if not crs.isValid():
            raise QgsProcessingException('座標系を指定してください。')
        extent = self.parameterAsExtent(parameters, self.EXTENT, context, crs)
        out_dir = self.parameterAsString(parameters, self.OUTPUT, context)
        os.makedirs(out_dir, exist_ok=True)

        steps = QgsProcessingMultiStepFeedback(len(keys) + 1, feedback)

        # ダウンロード(プラグインはタイルのレイヤごとに <レイヤ>_z16.gpkg を書く)
        sources = sorted({s for layer in LAYERS if layer[0] in keys for s in layer[2].split(',')})
        alg = QgsApplication.processingRegistry().algorithmById('gsivtdl:gsi_vt_downloader')
        options = alg.parameterDefinition('SOURCE_LAYER').options()
        index = {option.split(':')[0]: i for i, option in enumerate(options)}
        missing = [s for s in sources if s not in index]
        if missing:
            raise QgsProcessingException(f'プラグインにないレイヤです: {", ".join(missing)}')
        raw_dir = os.path.join(out_dir, DOWNLOAD_DIR)
        os.makedirs(raw_dir, exist_ok=True)
        for s in sources:
            path = os.path.join(raw_dir, f'{s}_z{ZOOM}.gpkg')
            if os.path.exists(path):
                os.remove(path)
        processing.run('gsivtdl:gsi_vt_downloader', {
            'INPUT_EXTENT': f'{extent.xMinimum()},{extent.xMaximum()},{extent.yMinimum()},{extent.yMaximum()} [{crs.authid()}]',
            'SOURCE_LAYER': [index[s] for s in sources],
            'ZOOM_LEVEL': ZOOM,
            'OUTPUT_FOLDER': raw_dir,
        }, context=context, feedback=steps, is_child_algorithm=True)

        # ダウンロードしたものは、プラグインの読み込みの代わりに、グループの中に非表示で読み込む
        to_load = context.layersToLoadOnCompletion()
        for path in [p for p in to_load if os.path.dirname(os.path.abspath(p)) == os.path.abspath(raw_dir)]:
            del to_load[path]
        context.setLayersToLoadOnCompletion(to_load)
        _POST_PROCESSORS.clear()
        group = f'地理院ベクトルタイル ({os.path.basename(os.path.normpath(out_dir))})'
        downloaded = []
        for s in sources:
            path = os.path.join(raw_dir, f'{s}_z{ZOOM}.gpkg')
            if not os.path.exists(path):
                continue
            downloaded.append(path)
            if s in CODE_STYLE:
                layer = QgsVectorLayer(path, s, 'ogr')
                self.style_by_code(layer, s, extra, feedback)
            self.load(context, path, f'{s}_z{ZOOM}', group, 'ダウンロードしたもの', len(ORDER) + sources.index(s), False)

        written = []
        for step, key in enumerate(keys, start=1):
            if feedback.isCanceled():
                break
            steps.setCurrentStep(step)
            name = LAYER_NAMES[key]
            source = next(layer[2] for layer in LAYERS if layer[0] == key)
            raw = [p for p in (os.path.join(raw_dir, f'{s}_z{ZOOM}.gpkg') for s in source.split(','))
                   if os.path.exists(p)]
            if not raw:
                feedback.pushWarning(f'{name}: 範囲に地物がありません。')
                continue
            path = os.path.join(out_dir, f'gsivt_{key}.gpkg')
            count = self.write_layer(key, raw, path, crs, extra, context, feedback)
            if count:
                written.append(path)
                self.load(context, path, f'gsivt_{key}', group, None, ORDER.index(key), True)

        return {self.OUTPUT: out_dir, 'FILES': written, 'DOWNLOADED': downloaded}

    def load(self, context, path, name, group, subgroup, rank, visible):
        if context.project() is None:
            return
        details = QgsProcessingContext.LayerDetails(name, context.project(), self.OUTPUT)
        processor = GroupPostProcessor(group, subgroup, rank, visible)
        _POST_PROCESSORS.append(processor)
        details.setPostProcessor(processor)
        context.addLayerToLoadOnCompletion(path, details)

    def style_by_code(self, layer, key, extra, feedback, all_checked=False):
        """ftCode ごとに色分けしたスタイルを gpkg に保存する。既定で使わないコードはチェックを外す"""
        value = QgsExpression(CODE_STYLE[key])
        classes = [c for c in CLASSES[key] if c[4] or (key, c[0]) in extra]
        rules = [(c, QgsExpression(c[1])) for c in CLASSES[key]]
        exp_context = QgsExpressionContext()
        exp_context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(layer))
        value.prepare(exp_context)
        for _, expression in rules:
            expression.prepare(exp_context)
        found = {}
        for feature in layer.getFeatures():
            exp_context.setFeature(feature)
            v = value.evaluate(exp_context)
            if v not in found:
                found[v] = (feature['ftCode'], next((c for c, e in rules if e.evaluate(exp_context)), None))
        categories = []
        shades = {}
        for v in sorted(found, key=lambda v: (int(str(v).split()[0]), v)):
            code, c = found[v]
            parts = str(v).split()
            rd = RDCTG.get(int(parts[1])) if key == 'road' and code in (2701, 2703) and parts[1].isdigit() else None
            if c is None:
                color, width, checked = '#b0b0b0', 0.25, all_checked
            else:
                n = shades.get(c[0], 0)
                shades[c[0]] = n + 1
                color = QColor(c[2]).darker(100 + 40 * n).name() if n else c[2]
                width, checked = c[3], all_checked or c in classes
            if rd:
                # 橋・高架は濃く
                color = QColor(rd[1])
                color = color.darker(140) if code == 2703 else color
                color, width = color.name(), rd[2] + (0.2 if code == 2703 else 0)
            label = f'{code} {CODE_NAMES.get(code, "")}'.strip()
            if key == 'road' and code in (2701, 2703):
                label += ' ' + (rd[0] if rd else f'rdCtg {parts[1]}')
            categories.append(QgsRendererCategory(v, make_symbol(layer.geometryType(), color, width), label, checked))
        layer.setRenderer(QgsCategorizedSymbolRenderer(CODE_STYLE[key], categories))
        message = save_style(layer, key, 'ftCode ごとの色分け')
        if message:
            feedback.pushWarning(f'{layer.name()}: スタイルを保存できません: {message}')

    def write_layer(self, key, raw, path, crs, extra, context, feedback):
        name = LAYER_NAMES[key]
        # 同じタイルのレイヤを分けて使うものは、相手の分類を数えない
        others = {
            'contour': code_range(7371, 7373), 'depth': code_range(7351, 7353),
            'elevation': codes(7711), 'sounding': codes(7201, 7701),
        }.get(key)
        classes = [c for c in CLASSES[key] if c[4] or (key, c[0]) in extra]
        rules = [(c[0], QgsExpression(c[1]), c in classes) for c in CLASSES[key]]
        ignore = QgsExpression(others) if others else None
        srcs = [QgsVectorLayer(p, key, 'ogr') for p in raw]

        # タイルのレイヤが複数のときは、欄をまとめる
        fields = QgsFields()
        fields.append(QgsField('class', QMetaType.Type.QString))
        for src in srcs:
            for field in src.fields():
                if field.name().lower() not in ('fid', 'mvt_id') and fields.lookupField(field.name()) < 0:
                    fields.append(field)
        wkb_type = QgsWkbTypes.promoteNonPointTypesToMulti(srcs[0].wkbType())

        options = QgsVectorFileWriter.SaveVectorOptions()
        options.driverName = 'GPKG'
        options.layerName = key
        options.fileEncoding = 'UTF-8'
        writer = QgsVectorFileWriter.create(path, fields, wkb_type, crs, context.transformContext(), options)
        if writer.hasError() != QgsVectorFileWriter.WriterError.NoError:
            raise QgsProcessingException(f'{path} を書き出せません: {writer.errorMessage()}')

        # 面はタイル・図郭・2500/25000 レベルの境目で切れているので、つなぐ(merge_pieces)
        dissolve = QgsWkbTypes.geometryType(wkb_type) == QgsWkbTypes.GeometryType.PolygonGeometry
        pieces = {}
        counts, skipped = {}, {}
        for src in srcs:
            # 記号のレイヤ(symbol)は三角点などだけを使うので、ほかの記号は数えない
            report = not src.source().split('|')[0].endswith(f'symbol_z{ZOOM}.gpkg')
            transform = QgsCoordinateTransform(src.crs(), crs, context.transformContext())
            exp_context = QgsExpressionContext()
            exp_context.appendScopes(QgsExpressionContextUtils.globalProjectLayerScopes(src))
            for _, expression, _ in rules:
                expression.prepare(exp_context)
            if ignore:
                ignore.prepare(exp_context)
            names = set(src.fields().names())
            for feature in src.getFeatures():
                exp_context.setFeature(feature)
                if ignore and ignore.evaluate(exp_context):
                    continue
                label = next((label for label, expression, _ in rules if expression.evaluate(exp_context)), None)
                if label is None or label not in [c[0] for c in classes]:
                    if report or label is not None:
                        code = (label or '分類なし', feature['ftCode'])
                        skipped[code] = skipped.get(code, 0) + 1
                    continue
                geometry = feature.geometry()
                attributes = [label] + [feature[f.name()] if f.name() in names else None
                                        for f in fields if f.name() != 'class']
                if dissolve:
                    # 境目がまっすぐなまま重なるよう、座標系を変える前につなぐ
                    pieces.setdefault(label, (transform, []))[1].append((geometry, attributes))
                    continue
                geometry.transform(transform)
                if QgsWkbTypes.isMultiType(wkb_type):
                    geometry.convertToMultiType()
                out = QgsFeature(fields)
                out.setGeometry(geometry)
                out.setAttributes(attributes)
                writer.addFeature(out)
                counts[label] = counts.get(label, 0) + 1
        for label, (transform, items) in pieces.items():
            for geometry, attributes in self.merge_pieces(items, fields):
                geometry.transform(transform)
                geometry.convertToMultiType()
                out = QgsFeature(fields)
                out.setGeometry(geometry)
                out.setAttributes(attributes)
                writer.addFeature(out)
                counts[label] = counts.get(label, 0) + 1
        del writer

        feedback.pushInfo(f'{name}: ' + ('、'.join(f'{l} {counts.get(l, 0)}' for l, *_ in classes)) + f' → {path}')
        if skipped:
            feedback.pushInfo(f'{name}: 書き出さなかった地物 ' + '、'.join(
                f'{l}({code}) {n}' for (l, code), n in sorted(skipped.items(), key=lambda kv: str(kv[0][1]))))
        if not counts:
            feedback.pushWarning(f'{name}: 使う分類の地物がありません。')
            os.remove(path)
            return 0

        # スタイルを gpkg に保存する(QGIS で開くとこのスタイルで表示される)。
        # 道路・河川・鉄道は ftCode ごと、ほかは分類ごとに色分けする
        layer = QgsVectorLayer(f'{path}|layername={key}', key, 'ogr')
        if key in CODE_STYLE:
            self.style_by_code(layer, key, extra, feedback, all_checked=True)
            return sum(counts.values())
        categories = [QgsRendererCategory(label, make_symbol(layer.geometryType(), color, width), label, True)
                      for label, _, color, width, _ in classes]
        layer.setRenderer(QgsCategorizedSymbolRenderer('class', categories))
        message = save_style(layer, key, '分類ごとの色分け')
        if message:
            feedback.pushWarning(f'{name}: スタイルを保存できません: {message}')
        return sum(counts.values())

    def merge_pieces(self, items, fields):
        """タイル・図郭・2500/25000 レベルの境目で切れた面をつなぐ。

        つなぎ目はタイルの座標系(Webメルカトル)で東西か南北にまっすぐな線なので、
        接している線がすべて縦か横の直線のときだけつなぐ。川と海、湖と川のように
        ほかの線で接している面(河口など)は別の面のまま残す。"""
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

        for i, g in enumerate(geometries):
            box = g.boundingBox()
            box.grow(0.05)
            for j in index.intersects(box):
                if j <= i or root(i) == root(j):
                    continue
                shared = boundaries[i].intersection(boundaries[j])
                if shared.isEmpty():
                    continue
                parts = shared.asGeometryCollection() if shared.isMultipart() else [shared]
                lines = [p.boundingBox() for p in parts if max(p.boundingBox().width(), p.boundingBox().height()) >= 0.5]
                if lines and all(min(b.width(), b.height()) < 0.1 for b in lines):
                    parent[root(j)] = root(i)

        groups = {}
        for i in range(len(items)):
            groups.setdefault(root(i), []).append(i)
        level = fields.lookupField('orgGILvl')
        merged = []
        for members in groups.values():
            attributes = list(items[members[0]][1])
            if len(members) == 1:
                merged.append((geometries[members[0]], attributes))
                continue
            # 境目には 1 mm ほどのすき間があるので、1 cm 太らせてつないでから戻す
            union = QgsGeometry.unaryUnion([geometries[i].buffer(0.01, 1) for i in members]).buffer(-0.01, 1)
            if level >= 0 and len({items[i][1][level] for i in members}) > 1:
                attributes[level] = None  # 2500 と 25000 レベルをつないだ面は orgGILvl を空にする
            for part in union.asGeometryCollection():
                if part.area() >= 0.01:  # 戻すときにできる面積のないかけらは捨てる
                    merged.append((part, attributes))
        return merged
