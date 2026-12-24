@echo off
rem 社内で入れる Salesforce の内部 ID を調べる（読むだけ。人が動かす）
pushd "%~dp0"
python main.py ids
set "EXIT_CODE=%ERRORLEVEL%"
popd
rem 人が結果を読めるよう、画面を残す
pause
exit /b %EXIT_CODE%
