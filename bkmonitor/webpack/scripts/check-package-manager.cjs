const { packageManager } = require('../package.json');
const [name, version] = packageManager.split('@');
const actual = process.env.npm_config_user_agent?.split(' ')[0];

if (actual !== `${name}/${version}`) {
  console.error(`Install dependencies with ${packageManager}. Run: npm install -g ${packageManager}`);
  process.exit(1);
}
