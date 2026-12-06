@echo off
chcp 65001 >nul
if "%~1"=="" (
    "C:\Users\PC\AppData\Local\Programs\Python\Python314\python.exe" "%~dp0pdf_parser.py"
    "C:\Users\PC\AppData\Local\Programs\Python\Python314\python.exe" "%~dp0strategy_cards.py" build
) else (
    "C:\Users\PC\AppData\Local\Programs\Python\Python314\python.exe" "%~dp0strategy_cards.py" %*
)
