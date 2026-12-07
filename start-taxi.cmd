@echo off
setlocal
pushd "%~dp0" || exit /b 1

set "BUILD_FLAG="
if "%~1"=="--build" set "BUILD_FLAG=--build"
set "DOCKER_DESKTOP=%ProgramFiles%\Docker\Docker\Docker Desktop.exe"
if exist "%DOCKER_DESKTOP%" set "PATH=%ProgramFiles%\Docker\Docker\resources\bin;%PATH%"

where docker >nul 2>&1
if errorlevel 1 (
    echo Docker Desktop is required: https://docs.docker.com/desktop/setup/install/windows-install/
    goto :failed
)

docker compose version >nul 2>&1
if errorlevel 1 (
    echo Docker Compose is unavailable. Update Docker Desktop and try again.
    goto :failed
)

docker info >nul 2>&1
if not errorlevel 1 goto :engine_ready

echo Starting Docker Desktop...
if exist "%DOCKER_DESKTOP%" (
    start "" "%DOCKER_DESKTOP%"
) else (
    docker desktop start --detach
    if errorlevel 1 goto :failed
)

for /L %%I in (1,1,90) do (
    docker info >nul 2>&1
    if not errorlevel 1 goto :engine_ready
    timeout /t 2 /nobreak >nul
)
echo Docker did not become ready. Check Docker Desktop and try again.
goto :failed

:engine_ready
docker compose up --wait --wait-timeout 180 %BUILD_FLAG%
if errorlevel 1 (
    echo Taxi could not start. Run docker compose logs to see service output.
    goto :failed
)

echo Swagger UI: http://localhost:8080/docs/
start "" "http://localhost:8080/docs/"
popd
exit /b 0

:failed
echo Taxi startup failed.
pause
popd
exit /b 1
