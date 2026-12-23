# SPDX-FileCopyrightText: 2026 Naoki IIMURA
# SPDX-License-Identifier: GPL-3.0-or-later

# 必要なモジュールのインポート
import os
import numpy as np
import processing
from osgeo import gdal
from scipy import ndimage
from qgis.PyQt.QtCore import QCoreApplication
from qgis.core import (
    QgsProcessing,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterRasterLayer,
    QgsProcessingParameterExtent,
    QgsProcessingParameterNumber,
    QgsProcessingParameterRasterDestination,
    QgsProcessingParameterFileDestination,
    QgsProcessingParameterMultipleLayers,
    QgsProcessingParameterString,
    QgsProcessingParameterDefinition,
    QgsProcessingUtils,
    QgsRasterLayer,
)


# クラスの名前と表示色(昭和新山で使ったフィラメントに近い色)
CLASSES = (
    ('濃い森', (63, 142, 67)),
    ('明るい森', (190, 207, 0)),
    ('赤茶の岩・土', (177, 85, 51)),
    ('白っぽい岩・裸地', (214, 197, 160)),
    ('草地・畑', (0, 174, 66)),
)


# sRGB(0〜255)を CIE L*a*b*(D65)にする
def srgb_to_lab(rgb):
    c = rgb / 255
    c = np.where(c > 0.04045, ((c + 0.055) / 1.055) ** 2.4, c / 12.92)
    m = np.array([[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]])
    xyz = c @ m.T / np.array([0.95047, 1, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return 116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])


# クラス定義 (プロセシングフレームワークを継承)
class LandcoverFromPhotoAlgorithm(QgsProcessingAlgorithm):
    # パラメータに使用するID
    INPUT = 'INPUT'
    EXTENT = 'EXTENT'
    BLUR = 'BLUR'
    SATURATION = 'SATURATION'
    DARK_SHARE = 'DARK_SHARE'
    RED = 'RED'
    WHITE = 'WHITE'
    MEADOW_SHARE = 'MEADOW_SHARE'
    SIEVE = 'SIEVE'
    OUTPUT = 'OUTPUT'
    PICKER = 'PICKER'
    DEM = 'DEM'
    PARTS = 'PARTS'
    LINE_WIDTH = 'LINE_WIDTH'
    SIZE = 'SIZE'
    TITLE = 'TITLE'
    PHOTO_RES = 'PHOTO_RES'
    PHOTO_OUT = 'PHOTO_OUT'

    # 多言語対応
    def tr(self, string):
        return QCoreApplication.translate('Processing', string)

    # インスタンス生成
    def createInstance(self):
        return LandcoverFromPhotoAlgorithm()

    # モジュール名(ユニークID)の定義
    def name(self):
        return 'landcoverfromphoto'

    # ツールボックスに表示される名称の定義
    def displayName(self):
        return self.tr('航空写真から土地の分類を作るツール (Landcover From Photo)')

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
            '航空写真(RGB)を色で5つに分けた分類のラスタを作ります。一括処理の [color] raster に使います。<br>'
            '値: 0 濃い森、1 明るい森、2 赤茶の岩・土、3 白っぽい岩・裸地、4 草地・畑<br><br>'
            '<b>【処理】</b><br>'
            '写真をぼかし、明るさを引き伸ばして(各色の 1%〜99.5%)彩度を上げてから、L*a*b* の色で分けます。<br>'
            '・緑でない(色相 95° 未満か彩度 18 未満)ところのうち、赤み(a*)が「赤茶にする赤み」より強く明るさ 35 より明るいものは赤茶、'
            '赤みがそれ以下で明るさが「白にする明るさ」より明るいものは白<br>'
            '・残りは、さらにぼかした明るさの暗いほうから「濃い森の割合」を濃い森、それ以外を明るい森にし、'
            '明るい森のうち緑で明るさが上位「草地の割合」に入るものを草地<br>'
            '最後に「吸収する塊の大きさ」より小さい塊を、いちばん近いほかのクラスにします。<br><br>'
            '<b>【留意事項】</b><br>'
            '使ったしきい値はラスタに記録され、「色えらび用のファイルを書き出すツール」で書き出すと、ブラウザの色えらびのページでしきい値を動かして試せます。<br>'
            '出力には色の表が入っているので、QGIS ではクラスの色で表示されます。レイヤ名には初期値から変えたしきい値が入ります。<br>'
            'いくつかの値を見比べるときは、ツールを右クリックして「バッチプロセスとして実行」を使うと、まとめて作れます。<br>'
            '<b>【地理院地図などの XYZ・WMS のレイヤ】</b><br>'
            '航空写真が XYZ タイルや WMS のレイヤのときは、まず範囲の部分を「地図をラスタに変換」で「写真の解像度」の GeoTIFF にしてから分けます'
            '(範囲の指定が必要です。タイルを読むので時間がかかります)。'
            '「切り出した写真」を指定するとその GeoTIFF を保存するので、2回目からはそれを航空写真に使えば速くなります。<br><br>'
            '<b>【色えらび用のファイル】</b><br>'
            '「色えらび用のファイル」を指定すると、続けて「色えらび用のファイルを書き出すツール」を流し、'
            'ブラウザの色えらびのページで開く JSON も作ります(DEM・別パーツ・線の幅・画像の大きさ・名前は、その JSON のための入力です)。'
            'ページでしきい値を動かして決めたら、その値でこのツールをもう一度流して分類を作ります(そのときは色えらび用のファイルを空にしてよい)。<br>'
            '割合は範囲全体の明るさから決まるので、範囲で結果が変わります。模型の範囲に合わせて切り抜くのがおすすめです。'
            '初期値は昭和新山(地理院のシームレス空中写真、1 m)に合わせた値です。'
        )

    # ツールの概要(ツールチップとして表示される)
    def shortDescription(self):
        return self.tr('航空写真を色で5つに分けた分類のラスタを作ります')

    # ツール実行画面の初期化(入力、出力パラメータの指定)
    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterRasterLayer(self.INPUT, self.tr('航空写真(RGB)')))
        self.addParameter(QgsProcessingParameterExtent(self.EXTENT, self.tr('範囲(模型の範囲)'), optional=True))
        for key, label, default, max_value in (
            (self.BLUR, 'ぼかす幅 (m)', 4.0, None),
            (self.SATURATION, '彩度の倍率', 1.6, None),
            (self.DARK_SHARE, '濃い森の割合 (%)', 65.0, 100.0),
            (self.RED, '赤茶にする赤み (a*)', 6.0, None),
            (self.WHITE, '白にする明るさ (L*)', 60.0, 100.0),
            (self.MEADOW_SHARE, '草地の割合 (明るさの上位 %)', 12.0, 100.0),
            (self.SIEVE, '吸収する塊の大きさ (m²)', 400.0, None),
        ):
            self.addParameter(QgsProcessingParameterNumber(
                key, self.tr(label), type=QgsProcessingParameterNumber.Double,
                defaultValue=default, minValue=0.0 if key != self.RED else -100.0,
                **({'maxValue': max_value} if max_value else {})))
        self.addParameter(QgsProcessingParameterRasterDestination(self.OUTPUT, self.tr('土地の分類')))
        # XYZ・WMS の写真を切り出すときの解像度と、切り出した写真の保存先(任意)
        resolution = QgsProcessingParameterNumber(self.PHOTO_RES, self.tr('写真の解像度 (m)(XYZ・WMS のとき)'),
                                                  type=QgsProcessingParameterNumber.Double, defaultValue=1.0, minValue=0.1)
        resolution.setFlags(resolution.flags() | QgsProcessingParameterDefinition.FlagAdvanced)
        self.addParameter(resolution)
        self.addParameter(QgsProcessingParameterRasterDestination(
            self.PHOTO_OUT, self.tr('切り出した写真(XYZ・WMS のとき、保存するなら)'), optional=True, createByDefault=False))
        # 色えらび用のファイル(任意)と、そのための入力(詳細パラメータ)
        self.addParameter(QgsProcessingParameterFileDestination(
            self.PICKER, self.tr('色えらび用のファイル(作るときだけ)'), 'JSON (*.json)', optional=True, createByDefault=False))
        extra = [
            QgsProcessingParameterRasterLayer(self.DEM, self.tr('色えらび: DEM(陰影用)'), optional=True),
            QgsProcessingParameterMultipleLayers(self.PARTS, self.tr('色えらび: 別パーツ(道路・川など)'), QgsProcessing.TypeVectorAnyGeometry, optional=True),
            QgsProcessingParameterNumber(self.LINE_WIDTH, self.tr('色えらび: 線の幅 (m)'), type=QgsProcessingParameterNumber.Double, defaultValue=20.0, minValue=0.0),
            QgsProcessingParameterNumber(self.SIZE, self.tr('色えらび: 画像の大きさ (px)'), defaultValue=600, minValue=100, maxValue=2000),
            QgsProcessingParameterString(self.TITLE, self.tr('色えらび: 名前(ページに表示)'), optional=True),
        ]
        for parameter in extra:
            parameter.setFlags(parameter.flags() | QgsProcessingParameterDefinition.FlagAdvanced)
            self.addParameter(parameter)

    # 処理アルゴリズムの定義
    def processAlgorithm(self, parameters, context, feedback):
        photo = self.parameterAsRasterLayer(parameters, self.INPUT, context)
        photo_out = None
        # XYZ・WMS などファイルでない写真は、範囲を GeoTIFF にしてから使う
        if photo.providerType() != 'gdal' or photo.source().startswith(('wms:', 'type=xyz')):
            if not parameters.get(self.EXTENT):
                raise QgsProcessingException('航空写真が XYZ・WMS のレイヤのときは、範囲を指定してください。')
            feedback.pushInfo('写真のレイヤを範囲で GeoTIFF にします(タイルを読むので時間がかかります)')
            photo_out = (self.parameterAsOutputLayer(parameters, self.PHOTO_OUT, context) if parameters.get(self.PHOTO_OUT)
                         else QgsProcessingUtils.generateTempFilename('photo.tif'))
            processing.run('native:rasterize', {
                'EXTENT': parameters[self.EXTENT],
                'EXTENT_BUFFER': 0,
                'TILE_SIZE': 1024,
                'MAP_UNITS_PER_PIXEL': self.parameterAsDouble(parameters, self.PHOTO_RES, context),
                'MAKE_BACKGROUND_TRANSPARENT': False,
                'LAYERS': [photo],
                'OUTPUT': photo_out,
            }, context=context, feedback=feedback, is_child_algorithm=True)
            photo = QgsRasterLayer(photo_out, '写真')
        if photo.bandCount() < 3:
            raise QgsProcessingException('航空写真は RGB の3バンドのラスタにしてください。')
        source = gdal.Open(photo.source())
        if parameters.get(self.EXTENT):
            extent = self.parameterAsExtent(parameters, self.EXTENT, context, photo.crs())
            source = gdal.Translate('', source, format='MEM', bandList=[1, 2, 3], projWin=[
                extent.xMinimum(), extent.yMaximum(), extent.xMaximum(), extent.yMinimum()])
        pixel = source.GetGeoTransform()[1]
        rgb = np.stack([source.GetRasterBand(i).ReadAsArray().astype(float) for i in (1, 2, 3)], -1)

        # ぼかして、明るさを引き伸ばし、彩度を上げる
        sigma = self.parameterAsDouble(parameters, self.BLUR, context) / pixel
        rgb = np.stack([ndimage.gaussian_filter(rgb[..., i], sigma) for i in range(3)], -1)
        low, high = np.percentile(rgb, 1, axis=(0, 1)), np.percentile(rgb, 99.5, axis=(0, 1))
        rgb = np.clip((rgb - low) / (high - low), 0, 1)
        gray = rgb.mean(-1, keepdims=True)
        rgb = np.clip(gray + (rgb - gray) * self.parameterAsDouble(parameters, self.SATURATION, context), 0, 1) * 255
        feedback.setProgress(30)

        lightness, a, b = srgb_to_lab(rgb)
        chroma = np.hypot(a, b)
        hue = np.degrees(np.arctan2(b, a)) % 360
        smooth = ndimage.gaussian_filter(lightness, 8 / pixel)
        classes = np.where(smooth < np.percentile(smooth, self.parameterAsDouble(parameters, self.DARK_SHARE, context)), 0, 1).astype(np.uint8)
        red = self.parameterAsDouble(parameters, self.RED, context)
        bare = (hue < 95) | (chroma < 18)
        classes[bare & (a > red) & (lightness > 35)] = 2
        classes[bare & (a <= red) & (lightness > self.parameterAsDouble(parameters, self.WHITE, context))] = 3
        meadow = np.percentile(lightness, 100 - self.parameterAsDouble(parameters, self.MEADOW_SHARE, context))
        classes[(classes == 1) & (lightness > meadow) & (hue >= 95)] = 4
        feedback.setProgress(60)

        # 小さな塊は、いちばん近いほかのクラスにする
        sieve = self.parameterAsDouble(parameters, self.SIEVE, context) / pixel ** 2
        for k in range(5):
            labels, count = ndimage.label(classes == k)
            if not count:
                continue
            sizes = ndimage.sum(np.ones_like(classes), labels, range(1, count + 1))
            small = np.isin(labels, np.nonzero(sizes < sieve)[0] + 1)
            if small.any():
                nearest = ndimage.distance_transform_edt(small, return_distances=False, return_indices=True)
                classes[small] = classes[tuple(i[small] for i in nearest)]
        for k, (name, _) in enumerate(CLASSES):
            feedback.pushInfo(f'{k} {name}: {(classes == k).mean() * 100:.1f}%')

        output = self.parameterAsOutputLayer(parameters, self.OUTPUT, context)
        result = gdal.GetDriverByName('GTiff').Create(output, classes.shape[1], classes.shape[0], 1, gdal.GDT_Byte, ['COMPRESS=DEFLATE'])
        result.SetGeoTransform(source.GetGeoTransform())
        result.SetProjection(source.GetProjection())
        band = result.GetRasterBand(1)
        table = gdal.ColorTable()
        for k, (name, rgb) in enumerate(CLASSES):
            table.SetColorEntry(k, (*rgb, 255))
        band.SetRasterColorTable(table)
        band.SetCategoryNames([name for name, _ in CLASSES])
        band.WriteArray(classes)
        # 使ったしきい値を記録する(色えらび用のファイルを書き出すツールが読み、ブラウザのページで調整の初期値にする)
        result.SetMetadata({f'LANDCOVER_{key}': f'{self.parameterAsDouble(parameters, key, context):g}'
                            for key in (self.BLUR, self.SATURATION, self.DARK_SHARE, self.RED, self.WHITE, self.MEADOW_SHARE, self.SIEVE)})
        result = None

        # レイヤ名に初期値から変えたしきい値を入れる(見比べるときにどの値で作ったか分かるように)
        changed = [f'{self.parameterDefinition(key).description().split(" (")[0]} {self.parameterAsDouble(parameters, key, context):g}'
                   for key in (self.BLUR, self.SATURATION, self.DARK_SHARE, self.RED, self.WHITE, self.MEADOW_SHARE, self.SIEVE)
                   if self.parameterAsDouble(parameters, key, context) != self.parameterDefinition(key).defaultValue()]
        if context.willLoadLayerOnCompletion(output):
            context.layerToLoadOnCompletionDetails(output).name = '土地の分類' + (' ' + '、'.join(changed) if changed else '')

        # 色えらび用のファイルも作る(色えらび用のファイルを書き出すツールを、同じ写真・範囲で流す)
        picker = self.parameterAsFileOutput(parameters, self.PICKER, context)
        results = {self.OUTPUT: output, **({self.PHOTO_OUT: photo_out} if photo_out and parameters.get(self.PHOTO_OUT) else {})}
        if not picker:
            return results
        feedback.pushInfo('色えらび用のファイルを書き出します')
        processing.run('script:colorpickerexport', {
            'CLASSES': output,
            'PHOTO': photo.source(),
            'DEM': parameters.get(self.DEM),
            'PARTS': parameters.get(self.PARTS),
            'LINE_WIDTH': self.parameterAsDouble(parameters, self.LINE_WIDTH, context),
            'EXTENT': parameters.get(self.EXTENT),
            'SIZE': self.parameterAsInt(parameters, self.SIZE, context),
            'TITLE': self.parameterAsString(parameters, self.TITLE, context) or os.path.splitext(os.path.basename(picker))[0],
            'OUTPUT': picker,
        }, context=context, feedback=feedback, is_child_algorithm=True)
        return {**results, self.PICKER: picker}
