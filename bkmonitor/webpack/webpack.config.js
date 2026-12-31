const CopyPlugin = require('copy-webpack-plugin');
const fs = require('node:fs');
const { availableParallelism } = require('node:os');
const path = require('node:path');
const webpack = require('webpack');

const { ensureApmVue3ForVue2 } = require('./webpack/ensure-apm-vue3-for-vue2');
const MonitorWebpackPlugin = require('./webpack/monitor-webpack-plugin');
const { transformAppDir, transformDistDir } = require('./webpack/utils');

const devProxyUrl = 'http://appdev.bktencent.com:9002';
const devHost = 'appdev.bktencent.com';
/** trace Worker 源码以字符串打入主 bundle，运行时通过 Blob URL 创建 Worker */
const setupTraceWorkerWebpack = config => {
  const workerRawRule = {
    resourceQuery: /raw/,
    type: 'asset/source',
  };
  const oneOfRule = config.module.rules.find(rule => rule.oneOf);
  if (oneOfRule) {
    oneOfRule.oneOf.unshift(workerRawRule);
    return;
  }
  config.module.rules.unshift(workerRawRule);
};

/** 两份预编译日志 SDK 内置了不同 Dexie patch，去掉双版本 throw，复用先注册的实例 */
const setupDexieDedupeWebpack = config => {
  config.module.rules.unshift({
    test: /[\\/]@blueking[\\/]monitor-(?:apm|trace)-log[\\/]main\.js$/,
    enforce: 'pre',
    loader: path.resolve(__dirname, './webpack/dexie-dedupe-loader.js'),
  });
};

const AUTH_HEADER_NAMES = new Set(['cookie', 'x-csrftoken']);
const localSettingsPath = path.resolve(__dirname, './local.settings.js');

// 会话和 CSRF Token 由浏览器提供，代理配置不能覆盖两者。
const omitAuthHeaders = (headers = {}) =>
  Object.fromEntries(Object.entries(headers).filter(([key]) => !AUTH_HEADER_NAMES.has(key.toLowerCase())));

module.exports = async (baseConfig, { production, app }) => {
  await ensureApmVue3ForVue2(app, production);
  const distUrl = path.resolve(`./${transformDistDir(app)}/`);
  const config = baseConfig;

  if (production) {
    // 多应用并行时限制每个进程池的大小，避免各应用都按整机核数创建 worker。
    const serial = process.env.BUILD_CONCURRENCY === '1';
    const workers = serial ? 1 : Math.min(4, Math.max(1, availableParallelism() - 1));
    for (const minimizer of config.optimization.minimizer) {
      if (minimizer.options?.parallel) minimizer.options.parallel = workers;
    }
    for (const rule of config.module.rules.flatMap(rule => rule.oneOf ?? [])) {
      if (!Array.isArray(rule.use)) continue;
      if (serial) {
        rule.use = rule.use.filter(loader => loader?.loader !== 'thread-loader');
      } else {
        for (const loader of rule.use) {
          if (loader?.loader === 'thread-loader') loader.options.workers = workers;
        }
      }
    }
  }

  setupDexieDedupeWebpack(config);
  if (app === 'trace') {
    setupTraceWorkerWebpack(config);
  }
  if (!production) {
    const { resolveDevProxy } = require('./webpack/dev-proxy');
    const local = fs.existsSync(localSettingsPath) ? require(localSettingsPath) : {};
    const { createDevServer } = require('./webpack/dev-server-registry');
    const devConfig = { host: devHost, devProxyUrl, ...resolveDevProxy(local) };
    const proxies = ['proxy', 'logProxy', 'tenantProxy']
      .map(key => devConfig[key])
      .filter(item => item?.target)
      .map(item => ({
        ...item,
        headers: omitAuthHeaders(item.headers),
        proxyTimeout: 5 * 60 * 1000,
        timeout: 5 * 60 * 1000,
      }));
    const server = await createDevServer({
      app,
      host: devConfig.host,
      port: devConfig.port,
      appPorts: devConfig.appPorts,
      proxies,
    });
    config.devServer = {
      ...server,
      client: {
        overlay: false,
      },
      open: false,
      static: [],
      watchFiles: [],
    };
    config.plugins.push(
      new webpack.DefinePlugin({
        ...(app === 'trace'
          ? {
              __VUE_OPTIONS_API__: 'true',
              __VUE_PROD_DEVTOOLS__: 'false',
              __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: 'false',
            }
          : {
              __VUE_PROD_HYDRATION_MISMATCH_DETAILS__: 'false',
            }),
        process: {
          env: {
            NODE_ENV: JSON.stringify('development'),
            proxyUrl: JSON.stringify(devConfig.devProxyUrl),
            devUrl: JSON.stringify(`${devConfig.host}:${server.port}`),
            devHost: JSON.stringify(`${devConfig.host}`),
            defaultBizId: JSON.stringify(`${devConfig.defaultBizId || 2}`),
            APP: JSON.stringify(`${app}`),
          },
        },
      })
    );
  } else if (app !== 'email') {
    config.plugins.push(
      new webpack.DefinePlugin({
        process: {
          env: {
            NODE_ENV: JSON.stringify('production'),
            APP: JSON.stringify(`${app}`),
          },
        },
      })
    );
    config.plugins.push(new MonitorWebpackPlugin(app));
  }
  const appDirName = transformAppDir(app);
  const appDir = `./src/${appDirName}/`;
  config.plugins.push(
    new CopyPlugin({
      patterns: [
        { from: path.resolve(`./public/${app}/`), to: distUrl },
        { from: path.resolve('./public/img'), to: path.resolve(distUrl, './img') },
      ].filter(Boolean),
    })
  );
  // 固定vue版本 分离vue3 和 vue2项目vue相关依赖
  let vueAlias = {};
  if (['apm', 'fta', 'pc', 'mobile'].includes(app)) {
    vueAlias = {
      vue$: path.resolve(`./src/${appDirName}/node_modules/vue/dist/vue.runtime.common.js`),
      'vue-i18n': path.resolve(__dirname, `./src/${appDirName}/node_modules/vue-i18n/dist/vue-i18n.esm.js`),
    };
  } else if (app === 'trace') {
    vueAlias = {
      vue$: path.resolve(__dirname, `./src/${appDirName}/node_modules/vue/dist/vue.runtime.esm-bundler.js`),
      // chat-x / ai-blueking 引用的 bkui-vue（含整包入口）指向 trace 的那份，避免打入第二份
      'bkui-vue$': path.resolve(__dirname, `./src/${appDirName}/node_modules/bkui-vue/lib/index.js`),
      'bkui-vue/dist/index.esm.js$': path.resolve(__dirname, `./src/${appDirName}/node_modules/bkui-vue/lib/index.js`),
    };
  }
  return {
    ...config,
    output: {
      publicPath: '',
      ...config.output,
      path: distUrl,
      uniqueName: app,
      clean: true,
    },
    entry: {
      ...config.entry,
      main: `./src/${appDirName}/index.ts`,
    },
    resolve: {
      ...config.resolve,
      alias: {
        '@': path.resolve(__dirname, appDir),
        '@router': path.resolve(`./src/${appDirName}/router/`),
        '@store': path.resolve(`./src/${appDirName}/store/`),
        '@page': path.resolve(`./src/${appDirName}/pages/`),
        '@api': path.resolve('./src/monitor-api/'),
        '@static': path.resolve('./src/monitor-static/'),
        '@common': path.resolve('./src/monitor-common/'),
        // 'monitor-trace-explore': path.resolve(__dirname, './monitor-trace-explore/index.js'),
        // 'monitor-alarm-center': path.resolve(__dirname, './monitor-alarm-center/index.js'),
        ...vueAlias,
      },
    },
    devtool: production ? 'hidden-source-map' : 'source-map',
    cache: production ? false : config.cache,
  };
};
