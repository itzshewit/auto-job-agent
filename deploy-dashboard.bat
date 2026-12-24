@echo off
REM Redeploy the dashboard to Vercel production from the current checkout.
REM Requires the Vercel token in VERCEL_TOKEN env var or paste it below.
cd /d "%~dp0"
if "%VERCEL_TOKEN%"=="" (
  echo Set VERCEL_TOKEN first, e.g.:
  echo   set VERCEL_TOKEN=your_token
  exit /b 1
)
npx vercel@latest deploy --prod --yes --token="%VERCEL_TOKEN%"
