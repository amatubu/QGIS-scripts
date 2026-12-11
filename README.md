# QGIS-scripts

地形の3Dプリント模型を作るための QGIS のモデルとスクリプトです。
基盤地図情報の DEM・水域(WA)・鉄道中心線(RailCL)・道路中心線などから、Blender(BlenderGIS)で読み込む地形の GeoTIFF と、川・池・湖・海・道路・鉄道の Shapefile を作ります。

## インストール

フォルダ構成は QGIS のプロファイルの `processing` フォルダと同じです。中身をそれぞれコピーし、QGIS を再起動します。

| リポジトリ | コピー先(macOS) |
|---|---|
| `models/` | `~/Library/Application Support/QGIS/QGIS3/profiles/default/processing/models/` |
| `scripts/` | `~/Library/Application Support/QGIS/QGIS3/profiles/default/processing/scripts/` |

モデルはプロセシングツールボックスの「モデル」、スクリプトは「スクリプト」→「Custom Polygon Tools」に表示されます。

## 一括処理 (terrain_batch.py)

設定ファイル `terrain.toml` に従って、DEM の結合から Blender 用の地形の間引きまでを順に実行します。Blender の設定があれば続けて STL を、`[3mf]` があれば Bambu Studio の 3MF まで書き出します。

1. DEM タイルを結合し(基盤地図情報の zip・xml は GeoTIFF に変換)、設定の座標系・解像度に変換
2. 湖底の標高(湖面標高 − 水深)を DEM に合成し、海などの NoData を 0 m にした DEM も作成
3. 海・湖を切り抜き
4. 池の処理 → 川の処理(池もマスクにして、池と重なる部分は川から除く)
5. 高速道路 → IC → 道路 → 鉄道の処理(経路点)→ 散策路
6. 陸地削り処理 → `body_full.tif`
7. Blender 用に間引き → `body.tif`
8. `blender_app` があれば、Blender で厚みをつけて STL を書き出し
9. `[3mf]` があれば、パーツを 1 つにまとめてフィラメントを割り当て、底面に出典表記を入れた 3MF を書き出し

`[dem]` 以外のセクション(`[lake]` `[sea]` `[dam]` `[river]` `[pond]` `[highway]` `[ic]` `[road]` `[railway]` `[trail]`)は、`terrain.toml` に書いたものだけを処理します。

道路・鉄道・散策路が重なるところは、高速道路 > IC > 道路 > 鉄道 > 散策路 の順に優先し、後のものから除きます。ただし道路は IC と同じ色で作るので、IC と重なる部分も残します。
- 高速道路は、端と角を平らにして拡幅し、「道路の縦断をなだらかにするツール」で高架が谷に落ち込まない高さをつけます。横断方向は水平です。`bridge` を書くと、谷を埋める幅より長い橋も、両端の高さを直線で結んだ高さにします。
- IC のランプは、高速道路と同じように端と角を平らにして拡幅し、「ICのランプに高さをつけるツール」で高速道路から一般道へ下りていく高さをつけます。厚みは高速道路と同じです(`[ic]` には `[highway]` も必要)。
- 道路・散策路は、端と角を丸めて拡幅し、DEM で高さをつけます。
- `[dam]` は、ダムの面(`area`)と、面と重ならない線(`line`、端を平らにして `buffer` で拡幅)をまとめ、つながったものごとに下の地面(DEM のピクセルにかかるところ)のいちばん高い標高を高さにします。Blender で `[blender] dam_extrude` だけ上に押し出し、底を地形まで下ろします。ダムの部分は川・池から除くので、川をまたぐダムも途切れません。地理院ベクトルタイルでは、面は 5401 ダム、線は 5501 ダム・5514 せきです(小さな砂防えん堤は線のせきだけ)。
- 道路・鉄道・散策路は、長い辺も地形に沿うように、Blender用に間引いた地形と同じ間隔(`blender_resolution`、10 m 未満なら 10 m)で頂点を足してから、元の DEM の高さをつけます(細かくしすぎると細長い三角形ができ、押し出したときに道路が波打つため)。
- 中心線からトンネル部分は除いておきます(鉄道は `type` 属性で自動的に除きます)。
- `[color]` は、`classes` ごとのポリゴン `color_<番号>.shp` を作ります。`raster`(土地の分類のラスタ。航空写真からは「航空写真から土地の分類を作るツール」で作れる)のときは、クラスごとにぼかして境界をならし、小さな塊を周りに吸収してから、なめらかなポリゴンにします。`layer`(地質図などのポリゴン)のときは、`field` の値が `value`(`["Zb", "Zp"]` のようなリストも可)のものをまとめます。どちらも道路・川などのまわりを除き、模型の側面に色が出ないよう、地形の外形から `edge` (mm)内側までにします。クラスに `contour`(m)を書くと、そのクラスは地表の皮ではなく、`contour` ごとの標高(`skip` の倍数を除く)に置いた `layers` 層の厚みの板を、ポリゴンの形に切り抜いたモディファイアになります。等高線を幅のあるポリゴンにしたものに使い、板は `layer_height`(積層ピッチ。Excel の値を `"=B18"` のように読める)と `first_layer`(1層目の厚み)から決まる層の境目にそろうので、色の切り替えが等高線の層だけで済みます。

### 実行方法

QGIS でプロジェクトを開き、ツールボックスの「地形模型の一括処理 (Terrain Batch)」を実行して `terrain.toml` を選びます。

ターミナルからも実行できます。モデルが「プロジェクトの座標系」に再投影するので、プロジェクトの指定が必要です。

```bash
/Applications/QGIS.app/Contents/MacOS/qgis_process run script:terrainbatch --PROJECT_PATH=/path/to/project.qgz --CONFIG=/path/to/terrain.toml
```

ターミナルから実行する場合、保存していない一時レイヤは使えません。gpkg などに保存したレイヤを指定してください。

### テンプレート

`templates/` に、設定ファイル `terrain.toml` とサイズ計算用の Excel(`サイズ計算用.xlsx`)のテンプレートがあります。プロジェクトのフォルダにコピーし、レイヤ名と Excel の値を書き換えて使います。Excel の値は西山の模型のものです。

### terrain.toml

```toml
excel = "サイズ計算用.xlsx"   # 設定値を読む Excel
crs = "EPSG:6679"            # 処理する座標系(平面直角座標系)
out_dir = "out"              # 出力フォルダ
clip = "clip_rect"           # 模型の範囲のポリゴン

# 続けて Blender で厚みをつけ、STL を書き出す(なければ QGIS の処理だけ)
blender_app = "/Applications/Blender.app/Contents/MacOS/Blender"
blender_script = "../blender_scripts/terrain_batch.py"

[dem]
tiles = ["*-10mB.tif"]       # DEM の GeoTIFF か基盤地図情報の zip・xml。* で複数ファイルをまとめて指定できる
resolution = 10              # 処理する解像度(m)
blender_resolution = 20      # Blender 用に間引いた解像度(m)

[lake]
layer = "lake_onuma_original"
depth_raster = "oonuma-konuma-dem-2025_ras"   # 水深のラスタ。なければ湖は湖面標高の平らな面になる
surface = "=J14"             # 湖面標高
cut_depth = "=R36"

[sea]
layer = "sea_original"
cut_depth = "=V36"

[river]
layer = "river_original"
buffer = "=B26"              # 拡幅(片側)
cut_depth = "=B36"
# surface = "outline"        # 水面の作り方。書かなければ "dem"。下の説明を参照

[pond]
layer = "pond_original"
buffer = "=F26"
cut_depth = "=F36"

[railway]
layer = "rail_all_xy"        # 鉄道中心線(type 属性あり)
route_points = "railway_route"
buffer = "=N26"
length = "=N27"

[highway]
layer = "highway_line"
buffer = "=J31"
window = 300                 # 谷を埋める幅(m)。これより狭い谷は埋める
smooth = 30                  # なだらかにする幅(m)
# bridge = '"ftCode" = 2703'   # 橋の中心線を選ぶ式。続いている橋を1本にまとめ、両端の高さを直線で結ぶ(谷を埋める幅より長い橋に)

[ic]
layer = "ic_line"           # ランプの中心線。高速道路の中心線・ほかのランプにつながる端は線の上に置く
buffer = "=J26"            # 一般道と同じ幅

[road]
layer = "road_line"
buffer = "=J26"
bridge = '"ftCode" = 2703'   # 省略可。橋の中心線を選ぶ式。橋を両端を結んだ高さまで上げ、下を地形まで埋める

[trail]
layer = "trail_line"
buffer = "=J48"

# 色分け(省略可): 土地の分類のラスタ(クラスの値の整数)から、クラスごとに地表の薄い皮のモディファイアを作る
#   classes に書いていないクラスは地形本体の色
# [color]
# raster = "landcover.tif"   # 土地の分類のラスタ。地質図などのポリゴンなら layer と field にする
# layer = "geological_map"   # field の値が value のポリゴンをまとめる(smooth・sieve は使わない)
# field = "SYMBOL"
# smooth = 4           # 境界をならすぼかし(m)
# sieve = 1000         # これより小さい塊(m²)は周りに吸収
# keep_out = 4         # 道路・川などのまわりは色をつけない(m)
# edge = 0.6           # 側面から内側に空ける幅(mm)
# top = 0.3            # 皮の上(地表から、mm)
# depth = 0.8          # 皮の下(地表から、mm)
# floor = 0.5          # 皮の下の限度(底面から、mm)
# classes = [
#   { value = 1, name = "森", filament = 4 },
#   { value = ["Zb", "Zp"], name = "岩屑なだれ", filament = 5 },   # layer のとき
# ]

[blender]                    # Blender での厚みづけ・書き出しに使う値(params.json に書き出す)
height_scale = "=B12"        # 高さ強調(倍)
base_z = "=E15"              # 土台の底面の高さ(高さ強調後)
river_extrude = "=B42"       # 厚み
river_lower = "=B45"         # 下げる幅
pond_extrude = "=F42"
pond_lower = "=F45"
lake_extrude = "=R42"        # 湖はモディファイアにするので、いちばん深い湖底まで届く厚み
lake_lower = "=B45"
sea_extrude = "=B42"
sea_lower = "=B45"
railway_extrude = "=N36"     # 地表から上に乗せる厚み
highway_extrude = "=J42"
road_extrude = "=J36"
trail_extrude = "=J53"
export_scale = "=G5"         # STL 書き出しスケール

[3mf]                        # Bambu Studio の 3MF にまとめる(不要ならセクションごと消す)
file = "terrain.3mf"         # out_dir に書き出すファイル名
template = "out/model.3mf"   # プリンタ・フィラメントの設定をコピーする 3MF(省略可)
filament = { body = 1, highway = 3, road = 6, river = 4, lake = 4 }   # パーツごとのフィラメント番号(書かないパーツは 1)
credit = """
基盤地図情報数値標高モデル
10mメッシュ及び基本項目を
加工して作成
"""                          # 底面に入れる出典表記(1〜3行)
credit_filament = 3          # 出典表記のフィラメント番号
# 側面に彫る文字(省略可。size は文字の高さ、x は外から見て側面の中央から右へ、z は底面から文字の中心まで。mm)
# side_text = [
#   { text = "Showa-Shinzan", side = "west", size = 7.5, x = 0, z = 5.5 },
# ]
```

- レイヤは、プロジェクトのレイヤパネルに表示される名前か、`terrain.toml` のフォルダからの相対パス(`river.gpkg|layername=river` など)で指定します。
- ベクタレイヤは `crs` の座標系に変換してから処理するので、元の座標系は問いません。
- `tiles` に基盤地図情報の DEM の zip・xml を書くと、QuickDEM4JP で GeoTIFF に変換して `work` に置きます(変換済みで zip より新しければ使い回す)。QuickDEM4JP プラグインが必要です。
- `tiles` のパターンが重なるところは、先に書いたパターンを優先し、そのタイルの NoData の部分だけ後のパターンで埋めます。たとえば `tiles = ["DEM/*DEM5A*.zip", "DEM/*DEM10B*.zip"]` なら、5A(航空レーザ)のあるところは 5A、ないところは 10B を使います。
- DEM は `clip` より少し(半ピクセル以上)広い範囲が必要です。DEM が `clip` とちょうど同じ範囲しかないときは、`clip` を1ピクセル内側にします。
- `"=B26"` のように書いた値は、`excel` の最初のシートのセルの値を読みます。読むのは Excel で最後に保存したときの計算結果なので、値を変えたら保存してから実行します。数値もそのまま書けます。
- 川・池・湖・海のレイヤは、WA などから手作業で分けて用意します。道路は種類ごとにレイヤを分けます。
- 池・川の処理はプロジェクトの座標系も使うので、プロジェクトの座標系を `crs` に合わせておきます。
- 川の処理のマスクには、海・湖に加えて池の処理の出力も渡し、池と重なる部分を川から除きます。陸地削り処理は川・池などを焼き込む順番が実行ごとに変わり、池と川が重なると池が川の深さだけ余計に削られることがあるためです。手作業でも、池の処理を先にして、その出力を川の処理のマスクに加えます。

### 出力

| ファイル | 内容 |
|---|---|
| `body.tif` | Blender 用に間引いた地形 |
| `body_full.tif` | 間引く前の地形 |
| `river.shp` / `pond.shp` | 川・池(高さ付き) |
| `lake.shp` / `sea.shp` | 湖・海 |
| `highway.shp` / `ic.shp` / `road.shp` / `trail.shp` | 高速道路・IC・道路・散策路(高さ付き) |
| `railway_black.shp` / `railway_white.shp` | 鉄道のパーツ(白黒交互、高さ付き) |
| `params.json` | 使った設定値の一覧 |
| `*.stl` / `terrain.blend` | Blender で書き出したパーツ(`blender_app` があるとき) |
| `[3mf]` の `file` に書いた名前の 3MF | Bambu Studio のプロジェクト(`[3mf]` があるとき) |

途中のファイルは出力フォルダの `work` に置かれます。

### params.json

一括処理で使った設定値を、`"セクション.キー": 値` の形で書き出したものです。Excel のセルを参照した値は、読み込んだ数値になります。

```json
{
  "lake.surface": 129.0,
  "river.buffer": 23.0,
  "river.cut_depth": 20.0,
  "crs": "EPSG:6679",
  "parts": ["lake", "sea", "pond", "river", "railway_black", "railway_white"],
  "blender.height_scale": 2.0,
  "blender.base_z": -200.0,
  "blender.river_extrude": 40.0,
  "blender.river_lower": 16.0,
  "blender.railway_extrude": 32.0,
  "blender.export_scale": 0.01
}
```

- `[river]` に `line`(線の川のレイヤ)と `line_buffer`(線の拡幅、片側)を書くと、面(`layer`、`buffer` で拡幅)と線をそれぞれ広げてからまとめて、川にします(`layer` は省いてもよい)。
- 川の水面は、標準(`[river] surface` を書かないか `"dem"`)では、削る前の地形を `surface.tif` として書き出し、Blender で川の水面をそれに沿わせます(`river_lower` だけ下げ、厚みは `river_extrude`)。水面・川底・削った地形が同じ格子の同じ DEM から決まるので、せきなどの段差があっても `cut_depth` を深くする必要がありません。使えるのは `river_lower` < 削り深さ(高さ強調後) < `river_lower` + `river_extrude` のときで、合わないときはログに警告を出して `"outline"` にします。`surface = "outline"` と書くと、これまでどおり輪郭の高さから水面を作ります。川が薄いと地形の色が透けて薄い色に見えるので、`river_extrude` はどちらのやり方でもある程度の厚みにします。
- `terrain.toml` の `[lake]` `[river]` などの数値は、QGIS の処理で使った値の記録です(Blender 側では `lake.surface` だけを使います)。
- `crs` は処理した座標系です。
- `parts` は出力したパーツ(Shapefile)の名前で、Blender 側はこれを読み込みます。
- `blender.*` は `terrain.toml` の `[blender]` の値で、QGIS では使わず、そのまま書き出します。
- `3mf.*` は `terrain.toml` の `[3mf]` の値で、同じく Blender 側で使います(`3mf.template` は絶対パスにします)。

`params.json` を [blender-scripts](https://github.com/amatubu/blender-scripts) の `terrain_batch.py` に渡すと、同じフォルダの出力を読み込んで厚みをつけ、パーツごとの STL と(`3mf.file` があれば)3MF を書き出します。

## 鉄道の経路点

「鉄道の処理(経路点)」と「鉄道ルートの縞分割ツール」は、経路点のレイヤを使って鉄道中心線から経路を取り出します。

- 点のレイヤに文字列の `route` フィールドを作り、経路ごとに同じ値を入れた点を、始点・(経由点)・終点の順に作ります。点は地物IDの順にたどります。
- 経路は経路点を通る最短経路です。複線や引き込み線は経路に入らない限り自動的に除かれます。別の線を通ってしまうときは経由点を足します。
- 始点・終点を模型の範囲の外に置くと、範囲の端まで確実に経路が通ります。
- 経路どうしが重なる部分は、地物IDの小さい点の経路を優先し、後の経路から除きます。並走していて先の経路の脇に細く残る部分も除きます。
  - 本線と線路を共用して分岐する経路は、後にします。始点は分岐点の付近の本線上に置いてかまいません。
  - 分岐してすぐトンネルに入る経路は、始点をそのトンネルの中に置きます。
  - 他の経路の上を横切る経路は、先にします。
- 区切りはトンネルの中も含めた距離で数えるので、トンネルの先でも白黒の交互が続きます。トンネル部分のパーツは出力されません。

## モデル

モデルの最初の入力は、名前が空(`''`)のパラメータになっています。

| モデル | 入力 | 出力 | 内容 |
|---|---|---|---|
| 川の処理 | 元データ(川)、バッファ幅、マスクレイヤ(海・湖など)、クリップレイヤ、DEM | `river_result_` | 再投影 → 拡幅 → 切り抜き → マスクとの差分 → DEM で高さ付け。中州などの穴はそのまま残す(Blender の terrain_addon で穴を考慮して面を張る) |
| 池の処理 | 元データ(池)、バッファ幅、マスクレイヤ、クリップレイヤ、DEM、`pond_cut_depth` | `pond_final_` | 再投影 → 拡幅 → 池の範囲の最低標高から削る深さを引いた値を `alti_set` に設定 → マスクとの差分 → 切り抜き |
| 海・湖の処理 | 元データ(海・湖)、標高、クリップレイヤ | `sea_lake_result_` | 融合 → 切り抜き → Z 値を設定 |
| 道路の処理 | 元データ(道路)、バッファ幅、クリップレイヤ、DEM | `road_final_` | 再投影 → 拡幅 → DEM で高さ付け → 切り抜き |
| 鉄道の処理 | 元データ(鉄道)、バッファ幅、区分長さ、クリップレイヤ、DEM | `railway_black_` / `railway_white_` | 線を区分長さで分割し、交互にグループ分けして拡幅。複線・トンネルなどは事前に手作業で整理する |
| 鉄道の処理（経路点） | 元データ(鉄道)、バッファ幅、区分長さ、クリップレイヤ、DEM、`route_points` | `railway_black_` / `railway_white_` | 経路点から経路を取り出して縞分割(鉄道ルートの縞分割ツール)→ DEM で高さ付け → 切り抜き |
| 陸地削り処理 | DEM、クリップレイヤ、川・池・湖・海のレイヤと削る深さ | `_dem_result` | DEM を切り抜き、NoData を 0 m で埋める。川・湖はその深さだけ下げ、海は −深さ、池は属性(`alti_set`)の標高にする。指定のないレイヤは飛ばす。焼き込む順番は決まらないので、レイヤどうしが重ならないようにしておく |
| 細い川の整理 | 川、幅 | `_result` | 穴を削除し、幅の分だけ縮めてから戻して、細い部分を除く |
| 等高線・標高点からDEMメッシュ生成 | 等高線、標高点、メッシュ幅、生成範囲 | `_dem_result` | 等高線をスムージング・高密度化して頂点を取り、標高点と合わせて線形補間で DEM を作る。標高は `alti` 属性 |
| 水深線・水深点からDEMメッシュ生成 | 水深線、水深点、メッシュ幅、生成範囲、切り抜き範囲 | `dem_result_` | 上と同じ方法で湖底などの DEM を作り、切り抜く |

## スクリプト

| スクリプト | 内容 |
|---|---|
| `terrain_batch.py` | 地形模型の一括処理。上記参照 |
| `road_profile.py` | 道路の縦断をなだらかにするツール。中心線に沿って DEM の標高を取り、「谷を埋める幅」より狭いくぼみを埋めてから「なだらかにする幅」で平滑化し、道路ポリゴンの各頂点にいちばん近い中心線の高さを Z として与える |
| `ic_profile.py` | ICのランプに高さをつけるツール。ランプの中心線の端と交差で高さを決め(高速道路につながる端は高速道路の高さ、行き止まりの端は上面が一般道の上面、高速道路の下は高速道路の底までくぐり、一般道の上は越える)、そのあいだを一定の勾配でつなぐ。高速道路から一般道へ進む向きに上り返さず、高速道路と隣り合うところは高速道路より高くしない。高速道路と重なる部分と、切り抜き範囲の端に残った道路幅の正方形より小さい切れ端は除く。ポリゴンの各頂点には、いちばん近い中心線の高さを Z として与える(横断方向は水平) |
| `landcover_from_photo.py` | 航空写真から土地の分類を作るツール。写真をぼかして明るさを引き伸ばし彩度を上げ、L*a*b* の色で 0 濃い森、1 明るい森、2 赤茶の岩・土、3 白っぽい岩・裸地、4 草地・畑 に分け、小さな塊をいちばん近いほかのクラスにする。出力は `[color] raster` に使う。しきい値の初期値は昭和新山に合わせた値。出力はクラスの色で表示され、レイヤ名に初期値から変えたしきい値が入るので、「バッチプロセスとして実行」でいくつかの値をまとめて作って見比べられる。「色えらび用のファイル」を指定すると、続けて `color_picker_export.py` も流して JSON を作る(DEM・別パーツなどは詳細パラメータ)。ページでしきい値を決めたら、その値でこのツールをもう一度流して分類を作る。航空写真は地理院地図などの XYZ・WMS のレイヤでもよい(範囲を「写真の解像度」の GeoTIFF にしてから分ける。「切り出した写真」で保存できる) |
| `color_picker_export.py` | 色えらび用のファイルを書き出すツール。分類のラスタ・航空写真・DEM・別パーツ(道路・川など)のレイヤから、縮小した分類・写真・補正写真・陰影図の画像と、分類ごとの名前・面積・補正写真の平均色を1つの JSON にまとめる。ブラウザの「地形模型の色えらび」のページ(`tools/color_picker.html` をダブルクリック)で開くと、持っているフィラメントから写真の色に近いものを分類ごとに選び、`[color] classes` と `filament` をコピーできる。地質図などのポリゴンは、一括処理の `[color]` に `layer` と `field` を書けば直接使えるので、このツールは不要。分類が `landcover_from_photo.py` の出力(使ったしきい値がラスタに記録されている)なら、ページでしきい値を動かすと、ファイルの写真で分けなおしたプレビューと候補の色が変わり、QGIS のツールに入れる値をコピーできる |
| `contour_polygons.py` | 等高線を色分け用のポリゴンにするツール。DEM を軽くならして主曲線・計曲線を作り、縮尺に合わせて模型上の線の幅(mm)のポリゴンにする(`kind` = `main`・`index`。詰まったところでつながっても、`contour` の板では等高線の高さの層にしか色がつかない)。内側の穴が「穴の最小幅」より細くなる小さな閉じた等高線は省く。出力は `[color] layer` に `field = "kind"` で使い、classes に `contour` を書くと等高線の高さの層だけの板になる |
| `rail_stripe_splitter.py` | 鉄道ルートの縞分割ツール。鉄道中心線と経路点から経路を取り出し、区分長さごとに区切って幅をつけたポリゴンを出力する。`order` は経路の始点からの番号、`group_id` は `order` を 2 で割った余り |
| `manhattan_hole_splitter.py` | 階段状に穴を分割するツール。穴あきポリゴンを、穴の重心どうしを結ぶ水平・垂直の階段状の線で分割する(BlenderGIS で穴あきポリゴンを正しく読み込むため) |
| `hole_aware_dissolve.py` | 穴を保護する条件付き隣接結合ツール。分割されたポリゴンを、穴ができない範囲で結合して数を減らす |

この 2 つは今のモデルでは使っていません。terrain_addon の「川・池・湖海の処理」が穴を考慮して面を張るので、穴あきポリゴンを分割する必要はなくなりました。

`manhattan_hole_splitter.py` と `hole_aware_dissolve.py` の出力に高さ(Z)が付いていると、BlenderGIS での読み込み時に面が乱れることがあります。その場合は「Separate objects」を有効にして読み込み、Blender で結合(Cmd-J)します。
