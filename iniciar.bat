@echo off
chcp 65001 >nul
title Vigia - avaliacao do Agente da Meia-Idade
cd /d "%~dp0"

if exist ".venv\Scripts\python.exe" goto instalar

echo Criando o ambiente virtual (.venv)...
for %%V in (3.12 3.13 3.11 3.10) do (
    py -%%V -c "import sys" >nul 2>&1 && (
        py -%%V -m venv .venv
        goto instalar
    )
)
python -m venv .venv
if errorlevel 1 (
    echo.
    echo Python nao encontrado. Instale o Python 3.12 em https://www.python.org/downloads/
    echo e marque a opcao "Add python.exe to PATH".
    pause
    exit /b 1
)

:instalar
call ".venv\Scripts\activate.bat"
if not exist ".venv\.instalado" (
    echo Instalando dependencias, na primeira vez leva alguns minutos...
    python -m pip install --upgrade pip
    python -m pip install -r requirements.txt
    if errorlevel 1 (
        echo.
        echo Erro ao instalar as dependencias. Veja a mensagem acima.
        pause
        exit /b 1
    )
    echo ok> ".venv\.instalado"
)

if not exist ".env" copy ".env.example" ".env" >nul

echo.
echo Abrindo a aplicacao ao vivo em http://localhost:8000
echo Para encerrar, feche esta janela ou aperte Ctrl+C.
echo.
python -m vigia app
pause
