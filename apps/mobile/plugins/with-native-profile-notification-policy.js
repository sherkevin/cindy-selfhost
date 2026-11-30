const { AndroidConfig, withAndroidManifest } = require('expo/config-plugins');

module.exports = config => withAndroidManifest(config, mod => {
  const app = AndroidConfig.Manifest.getMainApplicationOrThrow(mod.modResults);
  for (const name of ['firebase_messaging_auto_init_enabled', 'firebase_analytics_collection_enabled']) {
    AndroidConfig.Manifest.addMetaDataItemToMainApplication(app, name, 'false');
  }
  return mod;
});
