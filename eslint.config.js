import firebaseRulesPlugin from '@firebase/eslint-plugin-security-rules';

export default [
  {
    ignores: ['dist/**/*', 'node_modules/**/*', 'public/**/*', 'lib/**/*', 'data/**/*', 'server.ts'],
  },
  firebaseRulesPlugin.configs['flat/recommended'],
];
