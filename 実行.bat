@echo off
setlocal
rem このツールの起動用。RPA 基盤から呼ばれる入口でもある
rem (終了コードをそのまま返すので、pause は入れない)
rem comken の場所を変えたら、.vscode\settings.json も合わせて直す
set "PYTHON_LIBRARY=F:\dev\comken"
set "PYTHONPATH=%PYTHON_LIBRARY%;%PYTHONPATH%"
pushd "%~dp0" || exit /b 1
python main.py
set "EXIT_CODE=%ERRORLEVEL%"
popd
endlocal & exit /b %EXIT_CODE%
