@echo off
setlocal

if "%~1"=="" goto :demo
python "%~dp0peb.py" %*
exit /b %ERRORLEVEL%

:demo
REM Sample commands for ProjEB (Project Electronic Book)
set "_OWNED_DEMO_DIR="
set "_DEMO_DIR="
set "_CREATED_CSV="
set "_CREATED_PNG="
set "_CREATED_JPG="
set "_EXIT_CODE=0"

if defined PROJEB_CONFIG goto :demo_start
set "_DEMO_DIR=%TEMP%\projeb_demo_%RANDOM%_%RANDOM%"
mkdir "%_DEMO_DIR%" || goto :demo_fail
(
    echo [database]
    echo file = %_DEMO_DIR%\demo_binder.db
    echo [attachments]
    echo dir = %_DEMO_DIR%\attachments
    echo [backup]
    echo dir = %_DEMO_DIR%\backups
    echo [export]
    echo dir = %_DEMO_DIR%\exports
) > "%_DEMO_DIR%\demo_config.ini" || goto :demo_fail
set "PROJEB_CONFIG=%_DEMO_DIR%\demo_config.ini"
pushd "%_DEMO_DIR%" || goto :demo_fail
set "_OWNED_DEMO_DIR=1"

:demo_start

echo Testing ProjEB Commands...
echo.

REM Show version and initialize the system
echo Checking version and initializing...
python "%~dp0peb.py" version || goto :demo_fail
python "%~dp0peb.py" init || goto :demo_fail
echo.

REM Create, rename, and manage notebook status
echo Creating and managing notebooks...
python "%~dp0peb.py" create-notebook --name "Lab Work 2025" --description "Laboratory experiments and results for 2025" || goto :demo_fail
python "%~dp0peb.py" create-notebook --name "Research Papers" --description "Paper drafts and notes" || goto :demo_fail
python "%~dp0peb.py" rename-notebook --notebook "Research Papers" --new-name "Literature Review 2025" || goto :demo_fail
python "%~dp0peb.py" set-notebook-status --notebook "Literature Review 2025" --status archived || goto :demo_fail
python "%~dp0peb.py" set-notebook-status --notebook "Literature Review 2025" --status active || goto :demo_fail
echo.

REM List notebooks
echo Listing notebooks...
python "%~dp0peb.py" list-notebooks || goto :demo_fail
echo.

REM Create sample attachment files in CWD only if absent
if not exist "sample_data.csv" (
    echo time,value> "sample_data.csv"
    set "_CREATED_CSV=1"
)
if not exist "results.png" (
    echo placeholder_png> "results.png"
    set "_CREATED_PNG=1"
)
if not exist "observation.jpg" (
    echo placeholder_jpg> "observation.jpg"
    set "_CREATED_JPG=1"
)

REM Create entries
echo Creating entries...
python "%~dp0peb.py" create-entry --notebook "Lab Work 2025" --title "Experiment 001" --content "Initial setup test" --tags "setup,test" || goto :demo_fail
python "%~dp0peb.py" create-entry --notebook "Lab Work 2025" --title "Experiment 002" --content "Method validation" --tags "validation,method" || goto :demo_fail
echo.

REM Add attachments to entry
echo Adding entry with attachments...
python "%~dp0peb.py" create-entry --notebook "Lab Work 2025" --title "Experiment 003" --content "Results analysis" --attachments "sample_data.csv,results.png" --tags "analysis,results" || goto :demo_fail
echo.

REM List entries in a notebook
echo Listing entries in Lab Work 2025...
python "%~dp0peb.py" list-entries --notebook "Lab Work 2025" || goto :demo_fail
python "%~dp0peb.py" list-entries --notebook "Lab Work 2025" --tag "analysis" || goto :demo_fail
echo.

REM Create notes for an entry
echo Creating notes...
python "%~dp0peb.py" create-note --notebook "Lab Work 2025" --entry "Experiment 001" --content "Updated protocol" --tags "protocol,update" || goto :demo_fail
python "%~dp0peb.py" create-note --notebook "Lab Work 2025" --entry "Experiment 001" --content "New observations" --attachments "observation.jpg" || goto :demo_fail
echo.

REM List notes for an entry
echo Listing notes for Experiment 001...
python "%~dp0peb.py" list-notes --notebook "Lab Work 2025" --entry "Experiment 001" || goto :demo_fail
echo.

REM Test tag operations
echo Testing tag operations...
python "%~dp0peb.py" list-tags || goto :demo_fail
python "%~dp0peb.py" add-tag --notebook "Lab Work 2025" --entry "Experiment 001" --tag "draft" || goto :demo_fail
python "%~dp0peb.py" remove-tag --notebook "Lab Work 2025" --entry "Experiment 001" --tag "draft" || goto :demo_fail
python "%~dp0peb.py" delete-tag --tag "draft" || goto :demo_fail
python "%~dp0peb.py" rename-tag --old-tag "setup" --new-tag "initialization" || goto :demo_fail
python "%~dp0peb.py" merge-tags --tags "test,validation" --new-tag "verification" || goto :demo_fail
echo.

REM Search functionality
echo Testing search...
python "%~dp0peb.py" search --query "protocol" || goto :demo_fail
python "%~dp0peb.py" search --query "results" --tag "analysis" || goto :demo_fail
echo.

REM Export, import, and backup
echo Testing export, import, and backup...
python "%~dp0peb.py" export --output "export_data.json" --overwrite || goto :demo_fail
python "%~dp0peb.py" import --file "export_data.json" || goto :demo_fail
python "%~dp0peb.py" backup || goto :demo_fail
echo.

echo ProjEB test commands completed.
goto :demo_cleanup

:demo_fail
>&2 echo ERROR: Sample command failed in use_peb.bat
set "_EXIT_CODE=1"

:demo_cleanup
if defined _CREATED_CSV del /q "sample_data.csv" >nul 2>&1
if defined _CREATED_PNG del /q "results.png" >nul 2>&1
if defined _CREATED_JPG del /q "observation.jpg" >nul 2>&1
if defined _OWNED_DEMO_DIR (
    popd
    rmdir /s /q "%_DEMO_DIR%" >nul 2>&1
)
exit /b %_EXIT_CODE%
