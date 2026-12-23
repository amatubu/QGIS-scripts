#!/bin/sh
# SPDX-FileCopyrightText: 2026 Naoki IIMURA
# SPDX-License-Identifier: GPL-3.0-or-later
# QGIS に入っている Python を、画面なしで PyQGIS が使える設定で動かす(macOS 用)。
# 使い方: tools/qgis_python.sh スクリプト.py [引数...]
# QGIS の場所が違うときは QGIS_APP で指定する。
APP="${QGIS_APP:-/Applications/QGIS.app}/Contents"
export PYTHONHOME="$APP/Frameworks"
export PYTHONPATH="$APP/Resources/python:$APP/Resources/qgis/python/plugins"
export PROJ_DATA="$APP/Resources/qgis/proj"
export QT_QPA_PLATFORM=offscreen
exec "$APP/MacOS/python3.12" "$@"
