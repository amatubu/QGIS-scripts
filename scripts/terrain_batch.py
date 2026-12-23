# SPDX-FileCopyrightText: 2026 Naoki IIMURA
# SPDX-License-Identifier: GPL-3.0-or-later

# 必要なモジュールのインポート
import glob
import json
import os
import re
import shutil
import subprocess
import tomllib
import zipfile
import xml.etree.ElementTree as ET
import numpy as np
from osgeo import gdal, ogr, osr
from qgis.PyQt.QtCore import QCoreApplication
from qgis.core import (
    QgsCoordinateReferenceSystem,
    QgsProcessingAlgorithm,
    QgsProcessingContext,
    QgsProcessingException,
    QgsProcessingParameterFile,
    QgsExpression,
    QgsFeatureRequest,
    QgsGeometry,
    QgsPoint,
    QgsPointXY,
    QgsProject,
    QgsRasterLayer,
    QgsVectorLayer,
    QgsWkbTypes,
)
import processing
from scipy import ndimage


# Excel ファイル(xlsx)の最初のシートから、数値セルの値を {セル番地: 値} の辞書で返す
#   値は Excel で最後に保存したときの計算結果
def read_excel_values(path):
    ns = {
        'm': 'http://schemas.openxmlformats.org/spreadsheetml/2006/main',
        'r': 'http://schemas.openxmlformats.org/officeDocument/2006/relationships',
        'rel': 'http://schemas.openxmlformats.org/package/2006/relationships',
    }
    with zipfile.ZipFile(path) as z:
        # 最初のシートのファイル名をブックの定義から調べる
        workbook = ET.fromstring(z.read('xl/workbook.xml'))
        rel_id = workbook.find('m:sheets/m:sheet', ns).get('{%s}id' % ns['r'])
        rels = ET.fromstring(z.read('xl/_rels/workbook.xml.rels'))
        target = next(r.get('Target') for r in rels.findall('rel:Relationship', ns) if r.get('Id') == rel_id)
        sheet = ET.fromstring(z.read('xl/' + target.lstrip('/').removeprefix('xl/')))

    values = {}
    for cell in sheet.iter('{%s}c' % ns['m']):
        v = cell.find('m:v', ns)
        # 文字列(s, str, inlineStr)・エラー(e)・真偽値(b)は除く
        if v is not None and cell.get('t') in (None, 'n'):
            values[cell.get('r')] = float(v.text)
    return values


# クラス定義 (プロセシングフレームワークを継承)
class TerrainBatchAlgorithm(QgsProcessingAlgorithm):
    # パラメータに使用するID
    CONFIG = 'CONFIG'

    # 多言語対応
    def tr(self, string):
        return QCoreApplication.translate('Processing', string)

    # インスタンス生成
    def createInstance(self):
        return TerrainBatchAlgorithm()

    # モジュール名(ユニークID)の定義
    def name(self):
        return 'terrainbatch'

    # ツールボックスに表示される名称の定義
    def displayName(self):
        return self.tr('地形模型の一括処理 (Terrain Batch)')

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
            '設定ファイル(terrain.toml)に従って、DEMの結合から陸地削りまでを順に実行し、'
            'Blenderに読み込むGeoTIFFとShapefileを出力フォルダに書き出します。<br><br>'
            '<b>【レイヤの指定】</b><br>'
            '設定ファイルのレイヤは、プロジェクトのレイヤパネルに表示される名前か、設定ファイルのフォルダからの相対パスで指定します。'
            'ベクタレイヤはすべて設定ファイルの座標系(crs)に変換してから処理します。<br><br>'
            '<b>【DEM】</b><br>'
            '[dem] tiles には GeoTIFF か基盤地図情報の zip・xml を指定します。zip・xml は QuickDEM4JP で変換します。'
            '重なるところは先に書いたパターンのタイルを優先します。<br><br>'
            '<b>【設定値】</b><br>'
            '設定ファイルで "=B26" のように書いた値は、サイズ計算用のExcelのセルから読み込みます。'
            'Excelで値を変えたら保存してから実行してください。<br><br>'
            '<b>【出力】</b><br>'
            'body.tif（Blender用に間引いた地形）、body_full.tif（間引く前）、params.json（使った設定値の一覧）と、'
            '設定ファイルにある項目の Shapefile(lake、sea、dam、pond、river、highway、ic、road、railway_black、railway_white、trail、色分けの color_<番号>)<br>'
            'ダムは川・池より優先し、ダムの部分は川・池から除きます。<br>'
            '道路・鉄道・散策路が重なるところは、高速道路 > IC > 道路 > 鉄道 > 散策路 の順に優先します(道路は IC と同じ色なので、IC と重なる部分も残します)。<br>'
            '設定ファイルに blender_app と blender_script を書くと、続けて Blender で厚みをつけ、パーツごとの STL を書き出します。'
            '[3mf] も書くと、パーツをまとめてフィラメントを割り当て、底面に出典表記を入れた Bambu Studio の 3MF も書き出します。<br>'
            '途中のファイルは出力フォルダの work に置かれます。'
        )

    # ツールの概要(ツールチップとして表示される)
    def shortDescription(self):
        return self.tr('設定ファイルとExcelの値で、QGISの処理を一括実行します')

    # ツール実行画面の初期化(入力パラメータの指定)
    def initAlgorithm(self, config=None):
        self.addParameter(
            QgsProcessingParameterFile(
                self.CONFIG,
                self.tr('設定ファイル (terrain.toml)'),
                extension='toml'
            )
        )

    # 処理アルゴリズムの定義
    def processAlgorithm(self, parameters, context, feedback):
        config_path = self.parameterAsFile(parameters, self.CONFIG, context)
        base_dir = os.path.dirname(config_path)
        with open(config_path, 'rb') as f:
            config = tomllib.load(f)

        # 設定ファイルのフォルダからの相対パスを絶対パスにする(|layername=... はそのまま残す)
        def path(p):
            return os.path.join(base_dir, p)

        # レイヤ名(レイヤパネルに表示される名前)で探し、なければファイルのパスとして扱う
        project = context.project()
        # モデルは「プロジェクトの座標系」に変換するので、プロジェクトを開いていないときは設定ファイルの crs のプロジェクトを使う
        if not project or not project.fileName():
            project = QgsProject()
            project.setCrs(QgsCoordinateReferenceSystem(config['crs']))

        def layer(name, label):
            found = project.mapLayersByName(name)
            if found:
                return found[0]
            if not os.path.exists(path(name).split('|')[0]):
                raise QgsProcessingException(f'{label} のレイヤ「{name}」がプロジェクトにもフォルダにもありません。')
            return path(name)

        # "=B26" はExcelのセルの値、それ以外は数値として返す
        cells = read_excel_values(path(config['excel'])) if 'excel' in config else {}
        used = {}

        def value(section, key):
            v = config[section][key]
            if isinstance(v, str) and v.startswith('='):
                cell = v[1:]
                if cell not in cells:
                    raise QgsProcessingException(f'[{section}] {key} の Excel セル {cell} に数値がありません。')
                v = cells[cell]
            used[f'{section}.{key}'] = v
            return v

        out_dir = path(config['out_dir'])
        work_dir = os.path.join(out_dir, 'work')
        os.makedirs(work_dir, exist_ok=True)

        def out(name):
            return os.path.join(out_dir, name)

        def work(name):
            return os.path.join(work_dir, name)

        def run(alg, params):
            if feedback.isCanceled():
                raise QgsProcessingException('キャンセルされました。')
            feedback.pushInfo(f'--- {alg}')
            # 名前が空の入力('')を持つモデルを同じコンテクストで続けて実行すると、
            # 最初の値が使い回されるため、処理ごとにコンテクストを分ける
            step_context = QgsProcessingContext()
            step_context.copyThreadSafeSettings(context)
            step_context.setProject(project)
            return processing.run(alg, params, context=step_context, feedback=feedback, is_child_algorithm=True)

        crs = config['crs']

        # ベクタレイヤを設定ファイルの座標系にそろえる
        def reproject(source, name):
            run('native:reprojectlayer', {'INPUT': source, 'TARGET_CRS': crs, 'OUTPUT': work(name)})
            return work(name)

        clip = reproject(layer(config['clip'], 'clip'), 'clip.shp')
        clip_extent = QgsVectorLayer(clip, 'clip', 'ogr').extent()
        extent = f'{clip_extent.xMinimum()},{clip_extent.xMaximum()},{clip_extent.yMinimum()},{clip_extent.yMaximum()} [{crs}]'

        # 1. DEMのタイルを結合し、投影座標系に変換
        feedback.setProgressText('DEMの結合')
        resolution = config['dem']['resolution']
        # タイルは "*-10mB.tif" のようなパターンでも指定でき、重なるところは先に書いたパターンのタイルを優先する
        # 基盤地図情報の zip・xml は QuickDEM4JP で GeoTIFF に変換する(変換済みで zip より新しければ使い回す)
        tiles = []
        for pattern in config['dem']['tiles']:
            found = sorted(glob.glob(path(pattern)))
            feedback.pushInfo(f'DEMタイル {pattern}: {len(found)} 個')
            for tile in found:
                if tile.endswith(('.zip', '.xml')):
                    tif = work(os.path.splitext(os.path.basename(tile))[0] + '.tif')
                    if not os.path.exists(tif) or os.path.getmtime(tif) < os.path.getmtime(tile):
                        run('quickdemforjp:quickdemforjp', {'INPUT': tile, 'OUTPUT_GEOTIFF': tif})
                    tile = tif
                tiles.append(tile)
        if not tiles:
            raise QgsProcessingException(f'[dem] tiles に一致するファイルがありません: {config["dem"]["tiles"]}')
        # VRT は後に並べたタイルが上になり、NoData の部分は下のタイルが見える
        run('gdal:buildvirtualraster', {
            'INPUT': tiles[::-1],
            'RESOLUTION': 1,
            'SEPARATE': False,
            'OUTPUT': work('dem.vrt'),
        })
        run('gdal:warpreproject', {
            'INPUT': work('dem.vrt'),
            'TARGET_CRS': crs,
            'RESAMPLING': 1,
            'NODATA': -9999,
            'DATA_TYPE': 0,
            'EXTRA': f'-tr {resolution} {resolution} -tap',
            'OUTPUT': work('dem.tif'),
        })
        # 範囲の端の頂点に高さをつけられるよう、DEM は clip より半ピクセル以上広くないといけない
        if not QgsRasterLayer(work('dem.tif')).extent().contains(clip_extent.buffered(resolution / 2)):
            raise QgsProcessingException('DEM が clip の範囲を覆っていません。clip を DEM の内側にしてください。')

        # 2. 湖底の標高(湖面標高 - 水深)をDEMに合成し、海などのNoDataを0にした版も作る
        parts = []
        masks = []
        dem_lake = work('dem.tif')
        if 'lake' in config:
            feedback.setProgressText('湖の水深の合成')
            run('native:dissolve', {
                'INPUT': reproject(layer(config['lake']['layer'], '[lake] layer'), 'lake_src.shp'),
                'SEPARATE_DISJOINT': True,
                'OUTPUT': work('lake.shp'),
            })
            lake_surface = value('lake', 'surface')
            if 'depth_raster' in config['lake']:
                run('gdal:cliprasterbymasklayer', {
                    'INPUT': layer(config['lake']['depth_raster'], '[lake] depth_raster'),
                    'MASK': work('lake.shp'),
                    'CROP_TO_CUTLINE': True,
                    'NODATA': -9999,
                    'OUTPUT': work('lake_depth.tif'),
                })
                run('gdal:rastercalculator', {
                    'INPUT_A': work('lake_depth.tif'),
                    'BAND_A': 1,
                    'FORMULA': f'{lake_surface}-A',
                    'NO_DATA': -9999,
                    'OUTPUT': work('lake_height.tif'),
                })
                run('gdal:merge', {
                    'INPUT': [work('dem.tif'), work('lake_height.tif')],
                    'DATA_TYPE': 5,
                    'NODATA_INPUT': -9999,
                    'NODATA_OUTPUT': -9999,
                    'OUTPUT': work('dem_lake.tif'),
                })
            else:
                # 水深がないときは、湖を湖面標高の平らな面にする
                shutil.copyfile(work('dem.tif'), work('dem_lake.tif'))
                run('gdal:rasterize_over_fixed_value', {
                    'INPUT': work('lake.shp'),
                    'INPUT_RASTER': work('dem_lake.tif'),
                    'BURN': lake_surface,
                    'ADD': False,
                })
            dem_lake = work('dem_lake.tif')
            run('native:clip', {
                'INPUT': work('lake.shp'),
                'OVERLAY': clip,
                'OUTPUT': out('lake.shp'),
            })
            masks.append(work('lake.shp'))
            parts.append('lake')
        run('native:fillnodata', {
            'INPUT': dem_lake,
            'BAND': 1,
            'FILL_VALUE': 0,
            'OUTPUT': work('dem_sea0.tif'),
        })

        # 3. 海
        if 'sea' in config:
            feedback.setProgressText('海')
            sea = reproject(layer(config['sea']['layer'], '[sea] layer'), 'sea_src.shp')
            run('native:clip', {
                'INPUT': sea,
                'OVERLAY': clip,
                'OUTPUT': out('sea.shp'),
            })
            masks.append(sea)
            parts.append('sea')

        # 池・川のモデルはマスクが空だと失敗するので、湖も海もないときは地物のないレイヤを渡す
        if not masks:
            run('native:extractbyexpression', {
                'INPUT': clip,
                'EXPRESSION': 'false',
                'OUTPUT': work('no_mask.shp'),
            })
            masks.append(work('no_mask.shp'))

        # ダム(川・池より先に作り、川・池から除く)
        #   面(area)はそのまま、線(line)は面と重ならないものを幅 buffer (片側)のポリゴンにし、つながったものごとに
        #   下の地面(DEM のピクセルにかかるところ)のいちばん高い標高を Z にする。Blender で上に押し出し、底を地形まで下ろす
        if 'dam' in config:
            feedback.setProgressText('ダムの処理')
            dam = config['dam']
            pieces = []

            def dam_source(key, name):
                source = reproject(layer(dam[key], f'[dam] {key}'), f'dam_{name}_src.shp')
                if f'{key}_filter' in dam:
                    source = run('native:extractbyexpression', {
                        'INPUT': source,
                        'EXPRESSION': dam[f'{key}_filter'],
                        'OUTPUT': work(f'dam_{name}.shp'),
                    })['OUTPUT']
                return source

            if 'area' in dam:
                pieces.append(dam_source('area', 'area'))
            if 'line' in dam:
                lines = dam_source('line', 'line')
                if pieces:
                    lines = run('native:extractbylocation', {
                        'INPUT': lines,
                        'PREDICATE': [2],
                        'INTERSECT': pieces[0],
                        'OUTPUT': work('dam_line_outside.shp'),
                    })['OUTPUT']
                pieces.append(run('native:buffer', {
                    'INPUT': lines,
                    'DISTANCE': value('dam', 'buffer'),
                    'END_CAP_STYLE': 1,
                    'JOIN_STYLE': 1,
                    'MITER_LIMIT': 2,
                    'SEGMENTS': 8,
                    'OUTPUT': work('dam_line_buffer.shp'),
                })['OUTPUT'])
            run('native:mergevectorlayers', {'LAYERS': pieces, 'CRS': crs, 'OUTPUT': work('dam_merged.shp')})
            run('native:dissolve', {'INPUT': work('dam_merged.shp'), 'SEPARATE_DISJOINT': True, 'OUTPUT': work('dam_dissolved.shp')})
            run('native:clip', {'INPUT': work('dam_dissolved.shp'), 'OVERLAY': clip, 'OUTPUT': work('dam_clip.shp')})

            dem_ds = gdal.Open(work('dem_sea0.tif'))
            heights = dem_ds.GetRasterBand(1).ReadAsArray()
            mask = gdal.GetDriverByName('MEM').Create('', dem_ds.RasterXSize, dem_ds.RasterYSize, 1, gdal.GDT_Byte)
            mask.SetGeoTransform(dem_ds.GetGeoTransform())
            mask.SetProjection(dem_ds.GetProjection())
            source = ogr.Open(work('dam_clip.shp'))
            srs = osr.SpatialReference()
            srs.SetFromUserInput(crs)
            shp = ogr.GetDriverByName('ESRI Shapefile').CreateDataSource(out('dam.shp'))
            dams = shp.CreateLayer('dam', srs, ogr.wkbPolygon25D)
            for f in source.GetLayer():
                one = ogr.GetDriverByName('Memory').CreateDataSource('')
                one_layer = one.CreateLayer('one', srs)
                feature = ogr.Feature(one_layer.GetLayerDefn())
                feature.SetGeometry(f.GetGeometryRef())
                one_layer.CreateFeature(feature)
                band = mask.GetRasterBand(1)
                band.Fill(0)
                gdal.RasterizeLayer(mask, [1], one_layer, burn_values=[1], options=['ALL_TOUCHED=TRUE'])
                top = float(heights[band.ReadAsArray() == 1].max())
                for part in ogr.ForceToMultiPolygon(f.GetGeometryRef()):
                    g = part.Clone()
                    g.Set3D(True)
                    for r in range(g.GetGeometryCount()):
                        ring = g.GetGeometryRef(r)
                        for i in range(ring.GetPointCount()):
                            ring.SetPoint(i, ring.GetX(i), ring.GetY(i), top)
                    feature = ogr.Feature(dams.GetLayerDefn())
                    feature.SetGeometry(g)
                    dams.CreateFeature(feature)
            feedback.pushInfo(f'ダム: {dams.GetFeatureCount()} 個')
            shp = source = None
            masks.append(work('dam_clip.shp'))
            parts.append('dam')

        # 4. 池
        if 'pond' in config:
            feedback.setProgressText('池の処理')
            run('native:dissolve', {
                'INPUT': layer(config['pond']['layer'], '[pond] layer'),
                'SEPARATE_DISJOINT': True,
                'OUTPUT': work('pond_dissolved.shp'),
            })
            run('model:池の処理', {
                '': work('pond_dissolved.shp'),
                '2': value('pond', 'buffer'),
                '3': masks,
                '4': clip,
                'dem': work('dem.tif'),
                'pond_cut_depth': value('pond', 'cut_depth'),
                'pond_final_': out('pond.shp'),
            })
            parts.append('pond')

        # 5. 川
        if 'river' in config:
            feedback.setProgressText('川の処理')
            river = config['river']
            if 'line' in river:
                # 線(line)と面(layer)があるときは、それぞれの幅(line_buffer・buffer)で広げてからまとめ、
                #   川の処理には広げずに渡す
                pieces = []
                if 'layer' in river:
                    pieces.append(run('native:buffer', {
                        'INPUT': reproject(layer(river['layer'], '[river] layer'), 'river_area_src.shp'),
                        'DISTANCE': value('river', 'buffer'),
                        'SEGMENTS': 8,
                        'OUTPUT': work('river_area_buffer.shp'),
                    })['OUTPUT'])
                pieces.append(run('native:buffer', {
                    'INPUT': reproject(layer(river['line'], '[river] line'), 'river_line_src.shp'),
                    'DISTANCE': value('river', 'line_buffer'),
                    'SEGMENTS': 8,
                    'OUTPUT': work('river_line_buffer.shp'),
                })['OUTPUT'])
                run('native:mergevectorlayers', {'LAYERS': pieces, 'CRS': crs, 'OUTPUT': work('river_merged.shp')})
                river_source, river_buffer = work('river_merged.shp'), 0
            else:
                river_source, river_buffer = layer(river['layer'], '[river] layer'), value('river', 'buffer')
            run('native:dissolve', {
                'INPUT': river_source,
                'SEPARATE_DISJOINT': True,
                'OUTPUT': work('river_dissolved.shp'),
            })
            run('model:川の処理', {
                '': work('river_dissolved.shp'),
                '2': river_buffer,
                # 池と重なる部分も除く(陸地削りで池の高さと川の削りが両方かからないように)
                '3': masks + ([out('pond.shp')] if 'pond' in parts else []),
                '4': clip,
                'dem': work('dem_sea0.tif'),
                'river_result_': out('river.shp'),
            })
            parts.append('river')

        # 6. 道路・鉄道・散策路(高速 > IC > 道路 > 鉄道 > 散策路 の順に優先し、重なる部分は優先するほうに残す)
        covered = []

        # 線を拡幅して切り抜き、優先するものと重なる部分を除く
        def road_area(section, flat):
            lines = reproject(layer(config[section]['layer'], f'[{section}] layer'), f'{section}_src.shp')
            run('native:buffer', {
                'INPUT': lines,
                'DISTANCE': value(section, 'buffer'),
                'END_CAP_STYLE': 1 if flat else 0,
                'JOIN_STYLE': 1 if flat else 0,
                'MITER_LIMIT': 2,
                'SEGMENTS': 8,
                'DISSOLVE': True,
                'OUTPUT': work(f'{section}_buffer.shp'),
            })
            run('native:clip', {
                'INPUT': work(f'{section}_buffer.shp'),
                'OVERLAY': clip,
                'OUTPUT': work(f'{section}_clip.shp'),
            })
            area = without_covered(work(f'{section}_clip.shp'), section)
            covered.append(work(f'{section}_buffer.shp'))
            return lines, area

        def without_covered(source, name):
            if not covered:
                return source
            run('native:multidifference', {
                'INPUT': source,
                'OVERLAYS': list(covered),
                'OUTPUT': work(f'{name}_diff.shp'),
            })
            return work(f'{name}_diff.shp')

        # 地表の高さをつける(長い辺も地形に沿うよう、Blender用に間引いた地形と同じ間隔(10 m 以上)で頂点を足す)
        #   間隔を細かくしすぎると細長い三角形ができ、法線方向に押し出したときに道路が波打つ
        def drape(source, name):
            run('native:densifygeometriesgivenaninterval', {
                'INPUT': source,
                'INTERVAL': max(10, config['dem']['blender_resolution']),
                'OUTPUT': work(f'{name}_dense.shp'),
            })
            run('native:setzfromraster', {
                'INPUT': work(f'{name}_dense.shp'),
                'RASTER': work('dem_sea0.tif'),
                'BAND': 1,
                'NODATA': -9999,
                'SCALE': 1,
                'OFFSET': 0,
                'OUTPUT': out(f'{name}.shp'),
            })
            parts.append(name)

        if 'highway' in config:
            feedback.setProgressText('高速道路の処理')
            lines, area = road_area('highway', flat=True)
            bridges = None
            if 'bridge' in config['highway']:
                bridges = run('native:extractbyexpression', {
                    'INPUT': lines,
                    'EXPRESSION': config['highway']['bridge'],
                    'OUTPUT': work('highway_bridge.shp'),
                })['OUTPUT']
            run('script:roadprofile', {
                'INPUT': area,
                'LINES': lines,
                'BRIDGES': bridges,
                'DEM': work('dem_sea0.tif'),
                'WINDOW': value('highway', 'window'),
                'SMOOTH': value('highway', 'smooth'),
                'OUTPUT': out('highway.shp'),
            })
            parts.append('highway')

        # IC のランプ: 高速道路から一般道へ下りていく高さをつける(厚みは高速道路と同じ)
        if 'ic' in config:
            if 'highway' not in config:
                raise QgsProcessingException('[ic] を使うときは [highway] も指定してください。')
            feedback.setProgressText('ICの処理')
            height_scale = value('blender', 'height_scale')
            # 中心線ごとに別のポリゴンにし、高速道路と重なる部分は除く
            run('script:icprofile', {
                'LINES': reproject(layer(config['ic']['layer'], '[ic] layer'), 'ic_src.shp'),
                'BUFFER': value('ic', 'buffer'),
                'CLIP': clip,
                'HIGHWAY_LINES': work('highway_src.shp'),
                'HIGHWAY': out('highway.shp'),
                'ROADS': reproject(layer(config['road']['layer'], '[road] layer'), 'road_src.shp') if 'road' in config else None,
                'DEM': work('dem_sea0.tif'),
                'THICKNESS': value('blender', 'highway_extrude') / height_scale,
                'ROAD_THICKNESS': value('blender', 'road_extrude') / height_scale,
                'OUTPUT': out('ic.shp'),
            })
            parts.append('ic')

        # 橋: レーザー測量の地形には橋が写らず谷に落ちるので、橋の中心線の両端を直線で結んだ高さまで上げる
        #   橋の下は Blender で道路の底面を地形まで下ろして埋める
        def bridge_deck(name, lines, expression, buffer):
            dem_layer = QgsRasterLayer(work('dem_sea0.tif'))
            dem = dem_layer.dataProvider()
            spans = []
            for f in QgsVectorLayer(lines, 'lines', 'ogr').getFeatures(QgsFeatureRequest(QgsExpression(expression))):
                for part in f.geometry().constParts():
                    line = QgsGeometry(part.clone())
                    ends = [dem.sample(QgsPointXY(part.startPoint()), 1)[0], dem.sample(QgsPointXY(part.endPoint()), 1)[0]]
                    spans.append((line, line.length(), ends))
            feedback.pushInfo(f'橋: {len(spans)} 本')
            layer = QgsVectorLayer(out(f'{name}.shp'), name, 'ogr')
            layer.startEditing()
            for f in layer.getFeatures():
                g = f.geometry()
                for i, v in enumerate(list(g.vertices())):
                    z = v.z()
                    for line, length, (z0, z1) in spans:
                        along = line.lineLocatePoint(QgsGeometry(v.clone()))
                        if 0 < along < length and line.closestSegmentWithContext(QgsPointXY(v))[0] <= (buffer + 1) ** 2:
                            z = max(z, z0 + (z1 - z0) * along / length)
                    if z != v.z():
                        g.moveVertex(QgsPoint(v.x(), v.y(), z), i)
                layer.changeGeometry(f.id(), g)
            layer.commitChanges()

        if 'road' in config:
            feedback.setProgressText('道路の処理')
            lines, area = road_area('road', flat=False)
            drape(area, 'road')
            if 'bridge' in config['road']:
                bridge_deck('road', lines, config['road']['bridge'], value('road', 'buffer'))

        # 道路は IC と同じ色で作るので削らず、鉄道・散策路からは IC の部分を除く
        if 'ic' in config:
            covered.append(out('ic.shp'))

        if 'railway' in config:
            feedback.setProgressText('鉄道の処理')
            run('model:鉄道の処理（経路点）', {
                '': layer(config['railway']['layer'], '[railway] layer'),
                '2': value('railway', 'buffer'),
                '3': value('railway', 'length'),
                '4': clip,
                'dem': work('dem_sea0.tif'),
                'route_points': layer(config['railway']['route_points'], '[railway] route_points'),
                'railway_black_': work('railway_black.shp'),
                'railway_white_': work('railway_white.shp'),
            })
            for name in ('railway_black', 'railway_white'):
                drape(without_covered(work(f'{name}.shp'), name), name)
            covered.extend([work('railway_black.shp'), work('railway_white.shp')])

        if 'trail' in config:
            feedback.setProgressText('散策路の処理')
            drape(road_area('trail', flat=False)[1], 'trail')

        # 色分け: classes ごとのポリゴン color_<番号>.shp を作る(Blender で地表の薄い皮のモディファイアにする)
        #   raster: 土地の分類のラスタ(クラスの値)。クラスごとにぼかして一番強いクラスを選び直して境界をならし、
        #           小さな塊は周りに吸収してからポリゴンにし、線をなめらかにする
        #   layer: 地質図などのポリゴン。field の値が value(値のリストも可)のものをまとめる
        #   どちらも道路・川などのまわりは色なしにし、模型の側面に色が出ないよう、地形の外形から edge (mm)内側までにする
        if 'color' in config:
            feedback.setProgressText('色分けの処理')
            classes = config['color']['classes']
            keep_out = value('color', 'keep_out')
            # 地形は切り抜き範囲より Blender 用のセルの半分だけ内側までなので、そこから edge (mm)内側にする
            inner = QgsGeometry.unaryUnion([f.geometry() for f in QgsVectorLayer(clip, 'clip', 'ogr').getFeatures()])
            inner = inner.buffer(-value('color', 'edge') / value('blender', 'export_scale') - config['dem']['blender_resolution'] / 2, 8)
            keep = QgsGeometry.unaryUnion([f.geometry().buffer(keep_out, 4) for name in parts
                                           for f in QgsVectorLayer(out(f'{name}.shp'), name, 'ogr').getFeatures()])
            regions = [[] for _ in classes]
            if 'raster' in config['color']:
                run('gdal:warpreproject', {
                    'INPUT': path(config['color']['raster']),
                    'TARGET_CRS': crs,
                    'RESAMPLING': 0,
                    'TARGET_EXTENT': extent,
                    'OUTPUT': work('color_class.tif'),
                })
                src = gdal.Open(work('color_class.tif'))
                transform = src.GetGeoTransform()
                pixel = transform[1]
                values = src.ReadAsArray()
                sigma = value('color', 'smooth') / pixel
                # 0 は classes に書いていないクラス(地形本体の色)、i は classes の i 番目
                strength = [ndimage.gaussian_filter((~np.isin(values, [c['value'] for c in classes])).astype(np.float32), sigma)]
                strength += [ndimage.gaussian_filter((values == c['value']).astype(np.float32), sigma) for c in classes]
                index = gdal.GetDriverByName('MEM').Create('', values.shape[1], values.shape[0], 1, gdal.GDT_Byte)
                index.SetGeoTransform(transform)
                band = index.GetRasterBand(1)
                band.WriteArray(np.argmax(strength, 0).astype(np.uint8))
                sieve = value('color', 'sieve')
                gdal.SieveFilter(band, None, band, round(sieve / pixel ** 2), 8)
                found_source = ogr.GetDriverByName('Memory').CreateDataSource('found')
                found = found_source.CreateLayer('found', None, ogr.wkbPolygon)
                found.CreateField(ogr.FieldDefn('index', ogr.OFTInteger))
                gdal.Polygonize(band, band, found, 0)
                for f in found:
                    if not f.GetField('index'):
                        continue
                    g = QgsGeometry.fromWkt(f.GetGeometryRef().ExportToWkt())
                    regions[f.GetField('index') - 1].append(g.simplify(pixel).smooth(3, 0.25).removeInteriorRings(sieve).makeValid())
            else:
                source = QgsVectorLayer(reproject(layer(config['color']['layer'], '[color] layer'), 'color_src.gpkg'), 'color', 'ogr')
                field = config['color']['field']
                for f in source.getFeatures():
                    for i, c in enumerate(classes):
                        if f[field] in (c['value'] if isinstance(c['value'], list) else [c['value']]):
                            regions[i].append(f.geometry().makeValid())
            srs = osr.SpatialReference()
            srs.SetFromUserInput(crs)
            for i, (c, geometries) in enumerate(zip(classes, regions), 1):
                g = QgsGeometry.unaryUnion(geometries).difference(keep).intersection(inner)
                shp = ogr.GetDriverByName('ESRI Shapefile').CreateDataSource(out(f'color_{i}.shp'))
                polygons = shp.CreateLayer(f'color_{i}', srs, ogr.wkbPolygon)
                for part in g.asGeometryCollection():
                    if part.type() == QgsWkbTypes.PolygonGeometry and not part.isEmpty():
                        feature = ogr.Feature(polygons.GetLayerDefn())
                        feature.SetGeometry(ogr.CreateGeometryFromWkt(part.asWkt()))
                        polygons.CreateFeature(feature)
                feedback.pushInfo(f'色分け {c["name"]}: {polygons.GetFeatureCount()} 個')
                shp = None
            used['color.classes'] = classes
            for key in ('top', 'depth', 'floor'):
                value('color', key)
            if any('contour' in c for c in classes):
                value('color', 'layer_height')
                value('color', 'first_layer')

        # 7. 陸地削り(川・池・湖・海があるときだけ、その部分を削る)
        feedback.setProgressText('陸地削り')
        cut = {
            'dem': dem_lake,
            'clip_layer': clip,
            'river_depth': 0,
            '_dem_result': out('body_full.tif'),
        }
        for name in ('river', 'lake', 'sea'):
            if name in parts:
                cut[f'{name}_layer'] = out(f'{name}.shp')
                cut[f'{name}_depth'] = value(name, 'cut_depth')
        if 'pond' in parts:
            cut['pond_layer'] = out('pond.shp')
            cut['pond_depth_field_name'] = 'alti_set'
        run('model:陸地削り処理', cut)

        # 8. Blender用に地形を間引く(切り抜き範囲にぴったり合わせる)
        feedback.setProgressText('地形の間引き')
        blender_resolution = config['dem']['blender_resolution']
        run('gdal:warpreproject', {
            'INPUT': out('body_full.tif'),
            'RESAMPLING': 5,
            'TARGET_EXTENT': extent,
            'TARGET_RESOLUTION': blender_resolution,
            'OUTPUT': out('body.tif'),
        })
        # 川の水面(標準は "dem"): 削る前の地形から river_lower だけ下げた高さに沿わせる。
        #   "outline" はこれまでのやり方(輪郭の高さから面を張る)。
        #   dem は、削った底より上に水面があり(river_lower < 削り深さ)、厚みが底まで届く
        #   (削り深さ < river_lower + river_extrude)ときだけ使える。合わないときは outline にする。
        if 'river' in parts:
            mode = config['river'].get('surface', 'dem')
            if mode not in ('dem', 'outline'):
                raise QgsProcessingException(f'[river] surface は "dem" か "outline" にしてください({mode})。')
            blender = config.get('blender', {})
            if mode == 'dem' and all(k in blender for k in ('height_scale', 'river_lower', 'river_extrude')):
                cut = value('river', 'cut_depth') * value('blender', 'height_scale')   # 高さ強調後の削り深さ
                lower, extrude = value('blender', 'river_lower'), value('blender', 'river_extrude')
                if not lower < cut < lower + extrude:
                    feedback.pushWarning(
                        f'[river] surface = "dem" は使えないので "outline" にします。削り深さ(高さ強調後 {cut:g})が '
                        f'river_lower({lower:g})より深く、river_lower + river_extrude({lower + extrude:g})より浅い必要があります。')
                    mode = 'outline'
            # 削る前の地形も同じ格子で書き出す(Blender で水面の高さに使う)
            #   海などの値のないところは 0 にしたもの(値のないところがあると Blender で読み込めない)
            if mode == 'dem':
                run('gdal:warpreproject', {
                    'INPUT': work('dem_sea0.tif'),
                    'RESAMPLING': 5,
                    'TARGET_EXTENT': extent,
                    'TARGET_RESOLUTION': blender_resolution,
                    'OUTPUT': out('surface.tif'),
                })
            used['river.surface'] = mode

        # 使った設定値を書き出す(Blender側の処理でも使う)
        used['crs'] = crs
        used['parts'] = parts
        for key in config['blender']:
            value('blender', key)
        # Bambu Studio の 3MF にまとめるときの設定(Blender 側で使う)
        for key in config.get('3mf', {}):
            value('3mf', key)
        if 'template' in config.get('3mf', {}):
            used['3mf.template'] = path(config['3mf']['template'])
        with open(out('params.json'), 'w', encoding='utf-8') as f:
            json.dump(used, f, ensure_ascii=False, indent=2)
        for key, v in used.items():
            feedback.pushInfo(f'{key} = {v}')

        # 9. Blender で厚みをつけて STL を書き出す(設定ファイルに blender_app があるとき)
        if 'blender_app' in config:
            feedback.setProgressText('Blender で STL を書き出し')
            log_path = work('blender.log')
            with open(log_path, 'w', encoding='utf-8') as log:
                result = subprocess.run(
                    [config['blender_app'], '-b', '--python-exit-code', '1',
                     '--python', path(config['blender_script']), '--', out('params.json')],
                    stdout=log, stderr=subprocess.STDOUT,
                )
            if result.returncode != 0:
                raise QgsProcessingException(f'Blender の処理でエラーが発生しました。{log_path} を確認してください。')
            with open(log_path, encoding='utf-8') as log:
                for line in log:
                    if '.stl:' in line:
                        feedback.pushInfo(line.rstrip())

        return {}
