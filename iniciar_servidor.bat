@echo off
rem Sobe o sistema (API + tela) para a rede interna. Deixe esta janela aberta.
rem Requer: .venv criado na pasta pai e modulo4\dist gerado (npm run build).
cd /d "%~dp0.."
if not exist ".venv\Scripts\python.exe" (
  echo .venv nao encontrado em %CD%. Veja o README do modulo2.
  pause
  exit /b 1
)
if not exist "modulo4\node_modules" (
  echo Instalando dependencias do frontend - npm install...
  pushd modulo4
  call npm install
  if errorlevel 1 (
    popd
    pause
    exit /b 1
  )
  popd
)
echo.
echo Gerando frontend para a rede - npm run build...
pushd modulo4
call npm run build
if errorlevel 1 (
  echo Falha no build do modulo4. Corrija os erros acima.
  popd
  pause
  exit /b 1
)
popd
if not exist "modulo4\dist\index.html" (
  echo modulo4\dist\index.html nao foi gerado.
  pause
  exit /b 1
)
echo.
echo Acesse neste computador:  http://localhost:8000
echo Acesse de outros PCs:     http://%COMPUTERNAME%:8000
echo.
".venv\Scripts\python.exe" -m uvicorn modulo2.api:app --host 0.0.0.0 --port 8000
pause
