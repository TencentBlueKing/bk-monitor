/*
 * Tencent is pleased to support the open source community by making
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) available.
 *
 * Copyright (C) 2021 THL A29 Limited, a Tencent company.  All rights reserved.
 *
 * 蓝鲸智云PaaS平台 (BlueKing PaaS) is licensed under the MIT License.
 *
 * License for 蓝鲸智云PaaS平台 (BlueKing PaaS):
 *
 * ---------------------------------------------------
 * Permission is hereby granted, free of charge, to any person obtaining a copy of this software and associated
 * documentation files (the "Software"), to deal in the Software without restriction, including without limitation
 * the rights to use, copy, modify, merge, publish, distribute, sublicense, and/or sell copies of the Software, and
 * to permit persons to whom the Software is furnished to do so, subject to the following conditions:
 *
 * The above copyright notice and this permission notice shall be included in all copies or substantial portions of
 * the Software.
 *
 * THE SOFTWARE IS PROVIDED "AS IS", WITHOUT WARRANTY OF ANY KIND, EXPRESS OR IMPLIED, INCLUDING BUT NOT LIMITED TO
 * THE WARRANTIES OF MERCHANTABILITY, FITNESS FOR A PARTICULAR PURPOSE AND NONINFRINGEMENT. IN NO EVENT SHALL THE
 * AUTHORS OR COPYRIGHT HOLDERS BE LIABLE FOR ANY CLAIM, DAMAGES OR OTHER LIABILITY, WHETHER IN AN ACTION OF
 * CONTRACT, TORT OR OTHERWISE, ARISING FROM, OUT OF OR IN CONNECTION WITH THE SOFTWARE OR THE USE OR OTHER DEALINGS
 * IN THE SOFTWARE.
 */

const webpack = require('webpack');
const WebpackBar = require('webpackbar');
const path = require('path');
const fs = require('fs');
const MonacoWebpackPlugin = require('monaco-editor-webpack-plugin');
const LogWebpackPlugin = require('./webpack/log-webpack-plugin');
const CopyWebpackPlugin = require('copy-webpack-plugin');
const CliMonacoWebpackPlugin = require('monaco-editor-webpack-plugin');
const { createMonitorConfig } = require('./scripts/create-monitor');

const devPort = 8001;

function isE2eDevSettings() {
  return ['1', 'true', 'yes'].includes(String(process.env.BKLOG_E2E_DEV || '').toLowerCase());
}

function loadDevSettings() {
  const settingsPath = path.resolve(__dirname, './local.settings.js');
  if (!fs.existsSync(settingsPath)) {
    console.warn('[web-v2] 未找到 packages/web-v2/local.settings.js，/api 不会代理。登录 Cookie 放在 bklog/web/.cookie。');
    return null;
  }
  try {
    return require(settingsPath);
  } catch (error) {
    throw new Error(`加载 ${settingsPath} 失败: ${error.message}`);
  }
}

let devConfig = {
  port: devPort,
  proxy: [],
  cache: null,
};
const logPluginConfig = {
  pcBuildVariates: `
    <script>
      window.SITE_URL = '\${SITE_URL}'
      window.AJAX_URL_PREFIX = '\${AJAX_URL_PREFIX}'
      window.BK_STATIC_URL = '\${BK_STATIC_URL}'
      window.LOGIN_SERVICE_URL = '\${LOGIN_SERVICE_URL}'
      window.MONITOR_URL = '\${MONITOR_URL}'
      window.BKDATA_URL = '\${BKDATA_URL}'
      window.BKBASE_V4_URL = '\${BKBASE_V4_URL}'
      window.COLLECTOR_GUIDE_URL = '\${COLLECTOR_GUIDE_URL}'
      window.FEATURE_TOGGLE = \${FEATURE_TOGGLE | n}
      window.FEATURE_TOGGLE_WHITE_LIST = \${FEATURE_TOGGLE_WHITE_LIST | n}
      window.FEATURE_TOGGLE_BLACK_LIST = \${FEATURE_TOGGLE_BLACK_LIST | n}
      window.SPACE_UID_WHITE_LIST = \${SPACE_UID_WHITE_LIST | n}
      window.FIELD_ANALYSIS_CONFIG = \${FIELD_ANALYSIS_CONFIG | n}
      window.REAL_TIME_LOG_MAX_LENGTH = '\${REAL_TIME_LOG_MAX_LENGTH}'
      window.REAL_TIME_LOG_SHIFT_LENGTH = '\${REAL_TIME_LOG_SHIFT_LENGTH}'
      window.RUN_VER = '\${RUN_VER}'
      window.RUN_WEB_VERSION = '\${RUN_WEB_VERSION}'
      window.TITLE_MENU = '\${TITLE_MENU}'
      window.MENU_LOGO_URL = '\${MENU_LOGO_URL}'
      window.APP_CODE = '\${APP_CODE}'
      window.BK_DOC_URL = '\${BK_DOC_URL}'
      window.BK_FAQ_URL = '\${BK_FAQ_URL}'
      window.BK_DOC_QUERY_URL = '\${BK_DOC_QUERY_URL}'
      window.BK_HOT_WARM_CONFIG_URL = '\${BK_HOT_WARM_CONFIG_URL}'
      window.BIZ_ACCESS_URL = '\${BIZ_ACCESS_URL}'
      window.DEMO_BIZ_ID = \${DEMO_BIZ_ID}
      window.ES_STORAGE_CAPACITY = '\${ES_STORAGE_CAPACITY}'
      window.TAM_AEGIS_KEY = '\${TAM_AEGIS_KEY}'
      window.BK_LOGIN_URL = '\${BK_LOGIN_URL}'
      window.BK_DOC_DATA_URL = '\${BK_DOC_DATA_URL}'
      window.BK_PLAT_HOST = '\${BK_PLAT_HOST}'
      window.BK_ARCHIVE_DOC_URL = '\${BK_ARCHIVE_DOC_URL}'
      window.BK_ETL_DOC_URL = '\${BK_ETL_DOC_URL}'
      window.ASSESSMEN_HOST_COUNT = \${BK_ASSESSMEN_HOST_COUNT}
      window.ENABLE_CHECK_COLLECTOR = \${ENABLE_CHECK_COLLECTOR}
      window.IS_EXTERNAL = \${IS_EXTERNAL}
      window.BCS_WEB_CONSOLE_DOMAIN = '\${BCS_WEB_CONSOLE_DOMAIN}'
      window.VERSION = '\${VERSION}'
      window.BK_SHARED_RES_URL = '\${BK_SHARED_RES_URL}'
      window.BK_PAAS_API_HOST = '\${BK_PAAS_API_HOST}'
      % if context.get("ESB_DISABLED"):
      <% from django.utils.html import escapejs %>
      window.ESB_DISABLED = true
      window.BK_USER_WEB_API_URL = "\${BK_USER_WEB_API_URL | n,escapejs}"
      window.BK_USER_WEB_TENANT_ID = "\${BK_USER_WEB_TENANT_ID | n,escapejs}"
      % endif
      window.BK_USER_URL = '\${BK_USER_URL}'
      window.BK_IAM_URL = '\${BK_IAM_URL}'
      window.BK_IAM_APPLY_URL = '\${BK_IAM_APPLY_URL}'
      window.BK_LOG_ACCESS_GUIDE_URL = '\${BK_LOG_ACCESS_GUIDE_URL}'
      window.BK_LOG_PERMISSION_GUIDE_URL = '\${BK_LOG_PERMISSION_GUIDE_URL}'
      window.TGPA_SDK_DOC_URL = '\${TGPA_SDK_DOC_URL}'
      window.SHOW_PERSONAL_SETTINGS = \${SHOW_PERSONAL_SETTINGS}
      window.BKLOG_RUM = {
        enabled: \${BKLOG_RUM_ENABLED},
        sdk: "\${BKLOG_RUM_SDK}",
        endpoint: "\${BKLOG_RUM_ENDPOINT}",
        token: "\${BKLOG_RUM_TOKEN}",
      }
    </script>`,
};
if (isE2eDevSettings()) {
  const e2eSettingsPath = path.resolve(__dirname, './local.settings.e2e.js');
  if (!fs.existsSync(e2eSettingsPath)) {
    throw new Error('BKLOG_E2E_DEV is set but local.settings.e2e.js is missing');
  }
  devConfig = Object.assign({}, devConfig, require(e2eSettingsPath));
} else {
  const localConfig = loadDevSettings();
  if (localConfig) {
    devConfig = Object.assign({}, devConfig, localConfig);
  }
}
module.exports = (baseConfig, { app, mobile, production, fta, log: _log, email = false }) => {
  const isMonitorRetrieveBuild = ['apm', 'trace'].includes(process.env.MONITOR_APP) && production; // 判断是否监控检索构建
  const config = baseConfig;
  const webDistVersion = String(process.env.BKLOG_WEB_DIST_VERSION || 'v2').trim().toLowerCase() || 'v2';
  const distUrl = path.resolve(__dirname, '../../../static/dist', webDistVersion);
  if (!production) {
    // 开发环境：复制 @blueking/log-web 到静态目录，方便开发时访问
    const logWebDistPath = path.resolve(__dirname, './node_modules/@blueking/log-web/dist');
    const logWebDistExists = fs.existsSync(logWebDistPath);

    if (logWebDistExists) {
      config.plugins.push(
        new CopyWebpackPlugin({
          patterns: [
            {
              from: logWebDistPath,
              to: path.resolve(distUrl, './log-web1-dll'),
              noErrorOnMissing: true, // 如果包不存在，不报错
            },
          ],
        }),
      );
    }

    config.devServer = Object.assign({}, config.devServer || {}, {
      port: devConfig.port,
      host: '0.0.0.0',
      allowedHosts: 'all',
      open: false,
      client: {
        ...(config.devServer?.client || {}),
        overlay: {
          errors: true,
          warnings: false,
        },
      },
      static: [
        // 开发环境：优先直接从 node_modules 提供 log-web1-dll 资源
        // 只有当目录存在时才添加此配置
        ...(logWebDistExists
          ? [
            {
              directory: logWebDistPath,
              publicPath: '/static/dist/log-web1-dll',
              serveIndex: false, // 禁用目录索引
              watch: false, // 不监听文件变化
            },
            {
              directory: logWebDistPath,
              publicPath: '/log-web1-dll',
              serveIndex: false,
              watch: false,
            },
            {
              directory: path.resolve(logWebDistPath, './fonts'),
              publicPath: '/fonts',
              serveIndex: false,
              watch: false,
            },
          ]
          : []),
        // 添加静态目录，使 devServer 可以提供其他静态资源
        {
          directory: distUrl,
          publicPath: '/static/dist',
          serveIndex: false, // 禁用目录索引
        },
      ],
      // 配置 MIME 类型，确保 CSS 文件正确返回
      headers: {
        'Access-Control-Allow-Origin': '*',
      },
      proxy: Array.isArray(devConfig.proxy) ? [...devConfig.proxy] : devConfig.proxy,
    });
    config.plugins.push(
      new webpack.DefinePlugin({
        process: {
          env: {
            proxyUrl: JSON.stringify(devConfig.devProxyUrl),
            devUrl: JSON.stringify(`${devConfig.host}:${devConfig.port}`),
            devHost: JSON.stringify(`${devConfig.host}`),
            loginHost: JSON.stringify(devConfig.loginHost),
            loginUrl: JSON.stringify(`${devConfig.loginHost}/login/`),
            APP: JSON.stringify(`${process.env.MONITOR_APP}`),
            MONITOR_APP: JSON.stringify(`${process.env.MONITOR_APP}`),
          },
        },
      }),
    );
  } else if (!email && !isMonitorRetrieveBuild) {
    config.plugins.push(new LogWebpackPlugin({ ...logPluginConfig, mobile, fta }));
    config.plugins.push(
      new CopyWebpackPlugin({
        patterns: [
          {
            from: path.resolve(__dirname, './src/images/new-logo.svg'),
            to: path.resolve(distUrl, './img'),
          },
          // 复制 @blueking/log-web 整个 dist 目录到目标位置（V1版本兼容包）
          {
            from: path.resolve(__dirname, './node_modules/@blueking/log-web/dist'),
            to: path.resolve(distUrl, './log-web1-dll'),
            noErrorOnMissing: true, // 如果包不存在，不报错
          },
        ],
      }),
    );
    config.plugins.push(
      new webpack.DefinePlugin({
        process: {
          env: {
            NODE_ENV: JSON.stringify('production'),
            APP: JSON.stringify(`${app}`),
          },
        },
      }),
    );
  }
  // 监控检索构建
  if (isMonitorRetrieveBuild) {
    return createMonitorConfig(config);
  }
  config.plugins.forEach((item, index) => {
    if (item instanceof CliMonacoWebpackPlugin) {
      item.options.languages.push('yaml');
      item.options.languages.push('json');
      item.options.customLanguages = [
        {
          label: 'yaml',
          entry: 'monaco-yaml',
          worker: {
            id: 'monaco-yaml/yamlWorker',
            entry: 'monaco-yaml/yaml.worker',
          },
        },
      ];
      config.plugins[index] = new MonacoWebpackPlugin(item.options);
    }
  });
  return {
    ...config,
    ignoreWarnings: [
      ...(config.ignoreWarnings || []),
      {
        module: /@protobufjs\/inquire/,
        message: /Critical dependency: the request of a dependency is an expression/,
      },
    ],
    output: {
      ...config.output,
      path: distUrl,
    },
    entry: {
      ...config.entry,
      main: './src/main.js',
    },
    resolve: {
      ...config.resolve,
      alias: {
        vue$: 'vue/dist/vue.esm.js',
        '@': path.resolve(__dirname, 'src'),
      },
    },
    plugins: baseConfig.plugins.map((plugin) => {
      return plugin instanceof webpack.ProgressPlugin
        ? new WebpackBar({
          profile: true,
          name: `日志平台 ${production ? 'Production模式' : 'Development模式'} 构建`,
        })
        : plugin;
    }),
    cache: production
      ? false
      : {
        buildDependencies: {
          config: [__filename],
        },
        cacheDirectory: path.resolve(__dirname, '.cache'),
        name: `${process.env.MONITOR_APP || config.app}-cache`,
        type: 'filesystem',
      },
  };
};
