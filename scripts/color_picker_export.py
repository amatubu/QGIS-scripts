# SPDX-FileCopyrightText: 2026 Naoki IIMURA
# SPDX-License-Identifier: GPL-3.0-or-later

# 必要なモジュールのインポート
import base64
import json
import os
import re
import numpy as np
from osgeo import gdal, ogr, osr
from qgis.PyQt.QtCore import QCoreApplication
from qgis.core import (
    QgsCoordinateTransform,
    QgsProcessingAlgorithm,
    QgsProcessingException,
    QgsProcessingParameterRasterLayer,
    QgsProcessingParameterMultipleLayers,
    QgsProcessingParameterExtent,
    QgsProcessingParameterNumber,
    QgsProcessingParameterString,
    QgsProcessingParameterFileDestination,
    QgsProcessing,
    QgsWkbTypes,
)


# sRGB(0〜255)を CIE L*a*b*(D65)にする
def srgb_to_lab(rgb):
    c = rgb / 255
    c = np.where(c > 0.04045, ((c + 0.055) / 1.055) ** 2.4, c / 12.92)
    m = np.array([[0.4124, 0.3576, 0.1805], [0.2126, 0.7152, 0.0722], [0.0193, 0.1192, 0.9505]])
    xyz = c @ m.T / np.array([0.95047, 1, 1.08883])
    f = np.where(xyz > 0.008856, np.cbrt(xyz), 7.787 * xyz + 16 / 116)
    return 116 * f[..., 1] - 16, 500 * (f[..., 0] - f[..., 1]), 200 * (f[..., 1] - f[..., 2])


# 航空写真から土地の分類を作るツールのクラス名と、しきい値(パラメータの ID)と初期値
LANDCOVER_NAMES = ['濃い森', '明るい森', '赤茶の岩・土', '白っぽい岩・裸地', '草地・畑']
LANDCOVER_KEYS = {'BLUR': 4.0, 'SATURATION': 1.6, 'DARK_SHARE': 65.0, 'RED': 6.0, 'WHITE': 60.0, 'MEADOW_SHARE': 12.0, 'SIEVE': 400.0}


# 配列を PNG か JPEG にして base64 の文字列にする
def encode(array, driver):
    bands = array.reshape(array.shape[0], array.shape[1], -1)
    mem = gdal.GetDriverByName('MEM').Create('', bands.shape[1], bands.shape[0], bands.shape[2], gdal.GDT_Byte)
    for i in range(bands.shape[2]):
        mem.GetRasterBand(i + 1).WriteArray(bands[..., i])
    path = '/vsimem/colorpicker.' + driver.lower()
    gdal.GetDriverByName(driver).CreateCopy(path, mem, options=['QUALITY=85'] if driver == 'JPEG' else [])
    data = bytes(gdal.VSIGetMemFileBuffer_unsafe(path))
    gdal.Unlink(path)
    return base64.b64encode(data).decode()


# クラス定義 (プロセシングフレームワークを継承)
class ColorPickerExportAlgorithm(QgsProcessingAlgorithm):
    # パラメータに使用するID
    CLASSES = 'CLASSES'
    PHOTO = 'PHOTO'
    DEM = 'DEM'
    PARTS = 'PARTS'
    LINE_WIDTH = 'LINE_WIDTH'
    EXTENT = 'EXTENT'
    SIZE = 'SIZE'
    TITLE = 'TITLE'
    OUTPUT = 'OUTPUT'

    # 多言語対応
    def tr(self, string):
        return QCoreApplication.translate('Processing', string)

    # インスタンス生成
    def createInstance(self):
        return ColorPickerExportAlgorithm()

    # モジュール名(ユニークID)の定義
    def name(self):
        return 'colorpickerexport'

    # ツールボックスに表示される名称の定義
    def displayName(self):
        return self.tr('色えらび用のファイルを書き出すツール (Color Picker Export)')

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
            '分類のラスタと航空写真から、ブラウザの「色えらび」のページで読む JSON ファイルを書き出します。'
            'ページでは、持っているフィラメントのうち写真の色に近いものを分類ごとに選び、陰影つきのプレビューで確かめ、'
            '一括処理の [color] classes と filament をコピーできます。<br><br>'
            '<b>【入力】</b><br>'
            '・分類のラスタ: 値が 0〜199 のクラス番号のラスタ。名前はラスタのカテゴリ名(航空写真から土地の分類を作るツールの出力には入っています)、'
            'なければ「クラス 番号」になります<br>'
            '・航空写真: RGB のラスタ。分類ごとの平均の色を、明るさを引き伸ばし彩度を上げた写真で求めます<br>'
            '・DEM: あれば陰影図を作ります<br>'
            '・別パーツ: 道路や川など、色を別に決める部品のレイヤ。線は「線の幅」で太らせます。名前はレイヤ名です。'
            '重なるところは、模型と同じく道路などを川の上にします(名前に川・水・湖・池・海・river・water などが入るか、WA で始まるレイヤを水とみなします)<br><br>'
            '<b>【留意事項】</b><br>'
            '地質図などのポリゴンは、一括処理の [color] に layer と field を書けば直接使えるので、このツールは不要です。'
            '画像は長い辺を「画像の大きさ」にして入れるので、ファイルは数百 KB です。<br>'
            '分類のラスタが「航空写真から土地の分類を作るツール」の出力(しきい値を記録するようになってから作ったもの)なら、ページでしきい値を動かして分類を試せます'
            '(写真は分類のツールと同じものを、同じ範囲で入れてください)。'
        )

    # ツールの概要(ツールチップとして表示される)
    def shortDescription(self):
        return self.tr('ブラウザの色えらびのページで読むファイルを書き出します')

    # ツール実行画面の初期化(入力、出力パラメータの指定)
    def initAlgorithm(self, config=None):
        self.addParameter(QgsProcessingParameterRasterLayer(self.CLASSES, self.tr('分類のラスタ')))
        self.addParameter(QgsProcessingParameterRasterLayer(self.PHOTO, self.tr('航空写真(RGB)')))
        self.addParameter(QgsProcessingParameterRasterLayer(self.DEM, self.tr('DEM(陰影用)'), optional=True))
        self.addParameter(QgsProcessingParameterMultipleLayers(self.PARTS, self.tr('別パーツ(道路・川など)'), QgsProcessing.TypeVectorAnyGeometry, optional=True))
        self.addParameter(QgsProcessingParameterNumber(self.LINE_WIDTH, self.tr('線の幅 (m)'), type=QgsProcessingParameterNumber.Double, defaultValue=20.0, minValue=0.0))
        self.addParameter(QgsProcessingParameterExtent(self.EXTENT, self.tr('範囲(模型の範囲)'), optional=True))
        self.addParameter(QgsProcessingParameterNumber(self.SIZE, self.tr('画像の大きさ (px)'), defaultValue=600, minValue=100, maxValue=2000))
        self.addParameter(QgsProcessingParameterString(self.TITLE, self.tr('名前(ページに表示)'), optional=True))
        self.addParameter(QgsProcessingParameterFileDestination(self.OUTPUT, self.tr('色えらび用のファイル'), 'JSON (*.json)'))

    # 処理アルゴリズムの定義
    def processAlgorithm(self, parameters, context, feedback):
        layer = self.parameterAsRasterLayer(parameters, self.CLASSES, context)
        photo = self.parameterAsRasterLayer(parameters, self.PHOTO, context)
        if photo.bandCount() < 3:
            raise QgsProcessingException('航空写真は RGB の3バンドのラスタにしてください。')
        extent = self.parameterAsExtent(parameters, self.EXTENT, context, layer.crs()) if parameters.get(self.EXTENT) else layer.extent()
        size = self.parameterAsInt(parameters, self.SIZE, context)
        scale = max(extent.width(), extent.height()) / size
        width, height = round(extent.width() / scale), round(extent.height() / scale)
        bounds = [extent.xMinimum(), extent.yMinimum(), extent.xMaximum(), extent.yMaximum()]
        crs = layer.crs().toWkt()

        # すべて分類のラスタの座標系で、範囲と大きさをそろえて読む
        def warp(source, resampling, nodata):
            return gdal.Warp('', source, format='MEM', outputBounds=bounds, width=width, height=height,
                             dstSRS=crs, resampleAlg=resampling, dstNodata=nodata)

        source = gdal.Open(layer.source())
        names = source.GetRasterBand(1).GetCategoryNames() or []
        # 航空写真から土地の分類を作るツールの出力(しきい値が記録されている)なら、しきい値を入れる(ページで動かして試せる)
        #   カテゴリ名は QGIS が統計を書くときに消えることがあるので、そのときはツールのクラス名にする
        meta = source.GetMetadata() or {}
        landcover = None
        if all(f'LANDCOVER_{key}' in meta for key in LANDCOVER_KEYS):
            landcover = {'names': LANDCOVER_NAMES, 'defaults': LANDCOVER_KEYS,
                         'params': {key: float(meta[f'LANDCOVER_{key}']) for key in LANDCOVER_KEYS}}
            if not any(names):
                names = LANDCOVER_NAMES
        data = warp(source, 'mode', 255)
        classes = data.GetRasterBand(1).ReadAsArray().astype(np.uint8)
        values = [int(v) for v in np.unique(classes) if v < 200]
        if not values:
            raise QgsProcessingException('範囲の中に 0〜199 の値がありません。')

        # 写真は、明るさを引き伸ばして(各色の 1%〜99.5%)彩度を 1.6 倍にする(土地の分類のツールと同じ)
        data = warp(photo.source(), 'average', 0)
        rgb = np.stack([data.GetRasterBand(i).ReadAsArray() for i in (1, 2, 3)], -1).astype(float)
        inside = rgb.sum(-1) > 0
        low, high = np.percentile(rgb[inside], 1, axis=0), np.percentile(rgb[inside], 99.5, axis=0)
        enhanced = np.clip((rgb - low) / (high - low), 0, 1)
        gray = enhanced.mean(-1, keepdims=True)
        enhanced = np.clip(gray + (enhanced - gray) * 1.6, 0, 1) * 255
        feedback.setProgress(40)

        # 別パーツを 200 から順に焼きこむ(後のものが上になる)
        #   模型では道路が川の上を渡るので、名前が水らしいもの(川・湖・池・水域・WA など)を先に、それ以外を後に焼く
        parts = []
        layers = self.parameterAsLayerList(parameters, self.PARTS, context)
        layers.sort(key=lambda part: not re.search(r'川|河|水|湖|池|海|river|water|lake|pond|sea|^WA', part.name(), re.IGNORECASE))
        line_width = self.parameterAsDouble(parameters, self.LINE_WIDTH, context)
        target = gdal.GetDriverByName('MEM').Create('', width, height, 1, gdal.GDT_Byte)
        target.SetGeoTransform([bounds[0], scale, 0, bounds[3], 0, -scale])
        target.SetProjection(crs)
        target.GetRasterBand(1).WriteArray(classes)
        srs = osr.SpatialReference()
        srs.ImportFromWkt(crs)
        for value, part in enumerate(layers, 200):
            transform = QgsCoordinateTransform(part.crs(), layer.crs(), context.transformContext())
            mem = ogr.GetDriverByName('Memory').CreateDataSource('')
            out = mem.CreateLayer('part', srs)
            for feature in part.getFeatures():
                geometry = feature.geometry()
                geometry.transform(transform)
                if geometry.type() == QgsWkbTypes.LineGeometry:
                    geometry = geometry.buffer(line_width / 2, 8)
                f = ogr.Feature(out.GetLayerDefn())
                f.SetGeometry(ogr.CreateGeometryFromWkb(bytes(geometry.asWkb())))
                out.CreateFeature(f)
            gdal.RasterizeLayer(target, [1], out, burn_values=[value])
            parts.append({'value': value, 'name': part.name()})
        classes = target.GetRasterBand(1).ReadAsArray()
        for part in parts:
            part['area'] = round(float((classes == part['value']).mean() * 100), 1)

        lightness, a, b = srgb_to_lab(enhanced)
        result = []
        for v in values:
            mask = (classes == v) & inside
            if not mask.any():
                continue
            result.append({
                'value': v,
                'name': names[v] if v < len(names) and names[v] else f'クラス {v}',
                'rgb': [round(x) for x in enhanced[mask].mean(0)],
                'lab': [round(float(x[mask].mean()), 1) for x in (lightness, a, b)],
                'area': round(float(mask.mean() * 100), 1),
            })
            feedback.pushInfo(f'{v} {result[-1]["name"]}: {result[-1]["area"]}%')
        feedback.setProgress(70)

        # 陰影図(北西から、高さ 45°)
        shade = None
        if parameters.get(self.DEM):
            dem = warp(self.parameterAsRasterLayer(parameters, self.DEM, context).source(), 'bilinear', None)
            data = gdal.DEMProcessing('', dem, 'hillshade', format='MEM', computeEdges=True)
            shade = data.GetRasterBand(1).ReadAsArray()

        output = self.parameterAsFileOutput(parameters, self.OUTPUT, context)
        bundle = {
            'title': self.parameterAsString(parameters, self.TITLE, context) or os.path.splitext(os.path.basename(output))[0],
            'width': width, 'height': height, 'pixel': round(scale, 2),
            'classes': result, 'parts': parts, 'landcover': landcover,
            'cls': encode(classes, 'PNG'),
            'photo': encode(np.clip(rgb, 0, 255).astype(np.uint8), 'JPEG'),
            'enh': encode(enhanced.astype(np.uint8), 'JPEG'),
            'hs': encode(shade, 'JPEG') if shade is not None else None,
        }
        with open(output, 'w', encoding='utf-8') as f:
            json.dump(bundle, f, ensure_ascii=False)
        return {self.OUTPUT: output}
