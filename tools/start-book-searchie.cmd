@echo off
rem Start Book-Searchie on Windows: pick up new or changed books, then open the search page.
rem Double-click it, or make a desktop shortcut to it. Close the window to stop Book-Searchie.
title Book-Searchie
cd /d "%~dp0.."

if not exist ".venv\Scripts\book-searchie.exe" (
    echo Book-Searchie isn't installed in %CD%\.venv yet. See "Quick start" in README.md.
    goto failed
)

rem 'start' picks up new, changed and deleted books, then opens the search page.
echo Book-Searchie opens in your browser; close this window to stop it.
echo.
".venv\Scripts\book-searchie.exe" start
if errorlevel 1 goto failed
exit /b 0

:failed
echo.
echo Book-Searchie couldn't start. The message above says why.
pause
exit /b 1
