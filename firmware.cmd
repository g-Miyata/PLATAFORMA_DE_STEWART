@echo off
setlocal

REM Compila e grava os firmwares do ESP32-S3 com o arduino-cli (sem a Arduino IDE).
REM
REM   firmware.cmd setup                    instala core esp32 2.0.15 e bibliotecas (uma vez)
REM   firmware.cmd portas                   lista as portas COM com placa conectada
REM   firmware.cmd compilar SKETCH          so compila
REM   firmware.cmd gravar SKETCH COMx       compila e grava na placa
REM   firmware.cmd monitor COMx             abre o serial em 115200 (Ctrl+C sai)
REM
REM SKETCH: principal (PID dos atuadores), bno085 ou mpu6050 (transmissores),
REM ou o caminho de qualquer pasta de sketch.

set "PROJECT_DIR=%~dp0"
set "CODES_DIR=%PROJECT_DIR%esp32s3_codes\stewart-platform-control"
set "FQBN=esp32:esp32:esp32s3"
REM O core 3.x muda ledcSetup/ledcAttachPin e o callback do ESP-NOW: o codigo nao compila nele.
set "CORE=esp32:esp32@2.0.15"
set "ESP32_URL=https://espressif.github.io/arduino-esp32/package_esp32_index.json"

REM Procura o arduino-cli no PATH e nos locais padrao (terminal aberto antes da instalacao
REM ainda tem o PATH antigo).
set "CLI="
for /f "delims=" %%i in ('where arduino-cli 2^>nul') do if not defined CLI set "CLI=%%i"
if not defined CLI if exist "%ProgramFiles%\Arduino CLI\arduino-cli.exe" set "CLI=%ProgramFiles%\Arduino CLI\arduino-cli.exe"
if not defined CLI if exist "%LOCALAPPDATA%\Microsoft\WinGet\Links\arduino-cli.exe" set "CLI=%LOCALAPPDATA%\Microsoft\WinGet\Links\arduino-cli.exe"
if not defined CLI (
	echo arduino-cli nao encontrado. Instale com:
	echo winget install --id ArduinoSA.CLI -e
	exit /b 1
)

if /i "%~1"=="setup" goto setup
if /i "%~1"=="portas" goto portas
if /i "%~1"=="compilar" goto compilar
if /i "%~1"=="gravar" goto gravar
if /i "%~1"=="monitor" goto monitor
echo Uso:
echo   firmware.cmd setup
echo   firmware.cmd portas
echo   firmware.cmd compilar principal^|bno085^|mpu6050
echo   firmware.cmd gravar principal^|bno085^|mpu6050 COMx
echo   firmware.cmd monitor COMx
exit /b 1

:setup
echo Atualizando indice de placas...
"%CLI%" core update-index --additional-urls "%ESP32_URL%" || exit /b 1
echo Instalando %CORE% (baixa o toolchain, demora alguns minutos)...
"%CLI%" core install "%CORE%" --additional-urls "%ESP32_URL%" || exit /b 1
echo Instalando bibliotecas...
"%CLI%" lib update-index || exit /b 1
"%CLI%" lib install "SparkFun BNO08x Cortex Based IMU@1.0.6" "MPU6050_light" || exit /b 1
echo.
echo Pronto. Agora: firmware.cmd compilar principal
exit /b 0

:portas
"%CLI%" board list
exit /b %errorlevel%

:compilar
call :resolve_sketch "%~2" || exit /b 1
"%CLI%" compile --fqbn %FQBN% "%SKETCH%"
exit /b %errorlevel%

:gravar
call :resolve_sketch "%~2" || exit /b 1
if "%~3"=="" (
	echo Informe a porta. Portas com placa conectada:
	"%CLI%" board list
	exit /b 1
)
"%CLI%" compile --fqbn %FQBN% --upload --port %~3 "%SKETCH%"
exit /b %errorlevel%

:monitor
if "%~2"=="" (
	echo Informe a porta, ex.: firmware.cmd monitor COM5
	exit /b 1
)
"%CLI%" monitor --port %~2 --config baudrate=115200
exit /b %errorlevel%

REM %1 = apelido ou caminho. Define SKETCH com a pasta do sketch.
:resolve_sketch
set "SKETCH="
if /i "%~1"=="principal" set "SKETCH=%CODES_DIR%\pid-control-filter-spike-bno"
if /i "%~1"=="bno085" set "SKETCH=%CODES_DIR%\BNO085"
if /i "%~1"=="mpu6050" set "SKETCH=%CODES_DIR%\mpu-6050"
if not defined SKETCH if not "%~1"=="" set "SKETCH=%~f1"
if not defined SKETCH (
	echo Informe o sketch: principal, bno085, mpu6050 ou o caminho da pasta.
	exit /b 1
)
if not exist "%SKETCH%" (
	echo Pasta do sketch nao encontrada: %SKETCH%
	exit /b 1
)
exit /b 0
