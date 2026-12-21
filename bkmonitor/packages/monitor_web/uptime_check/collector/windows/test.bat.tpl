@echo off
echo {{ divide_symbol | safe }}
if not exist "{{ download_path | safe }}" md "{{ download_path | safe }}"

set "config_b64=%TEMP%\bkmonitorbeat_{{ temporary_file_id }}.b64"
(
echo -----BEGIN CERTIFICATE-----
{% for line in test_config_b64_lines %}echo {{ line }}
{% endfor %}echo -----END CERTIFICATE-----
) > "%config_b64%" || exit /b 1

"%SystemRoot%\System32\certutil.exe" -f -decode "%config_b64%" "{{ test_config_file_path | safe }}" >nul
set "config_status=%ERRORLEVEL%"
del /q "%config_b64%"
if not "%config_status%"=="0" exit /b %config_status%

cd /d "{{ setup_path | safe }}"

bkmonitorbeat.exe -T  -c "{{ test_config_file_path | safe }}" || exit 1