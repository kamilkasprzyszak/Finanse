@echo off
chcp 65001 >nul
if "%~1"=="" (
    "C:\Users\PC\AppData\Local\Programs\Python\Python314\python.exe" "%~dp0colab_generator.py" test-top -n 5
) else (
    "C:\Users\PC\AppData\Local\Programs\Python\Python314\python.exe" "%~dp0colab_generator.py" %*
)
