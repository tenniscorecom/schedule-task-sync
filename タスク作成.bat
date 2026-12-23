@echo off
rem タスク作成の起動用。終了コードをそのまま返す（RPA から呼んでも止まらないよう pause は入れない）
pushd "%~dp0"
python main_create.py
set "EXIT_CODE=%ERRORLEVEL%"
popd
exit /b %EXIT_CODE%
