#!/bin/bash
echo "{{ divide_symbol | safe }}"
mkdir -p {{ download_path | safe }}

printf '%s\n' {{ test_config_literal | safe }} > {{ test_config_file_path | safe }} || exit 1

cd {{ setup_path | safe }}
./bkmonitorbeat -T  -c {{ test_config_file_path | safe }}
code=$?

# rm -f {{ test_config_file_path | safe }}  >/dev/null 2>&1

exit $code
