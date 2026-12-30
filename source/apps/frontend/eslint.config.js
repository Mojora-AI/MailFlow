import js from '@eslint/js'
import globals from 'globals'
import reactHooks from 'eslint-plugin-react-hooks'
import reactRefresh from 'eslint-plugin-react-refresh'
import tseslint from 'typescript-eslint'

export default tseslint.config(
  { ignores: ['dist', 'coverage', 'node_modules'] },
  {
    extends: [js.configs.recommended, ...tseslint.configs.recommended],
    files: ['**/*.{ts,tsx}'],
    languageOptions: {
      ecmaVersion: 2022,
      globals: { ...globals.browser, ...globals.node },
    },
    plugins: {
      'react-hooks': reactHooks,
      'react-refresh': reactRefresh,
    },
    rules: {
      ...reactHooks.configs.recommended.rules,
      'react-refresh/only-export-components': ['warn', { allowConstantExport: true }],
      '@typescript-eslint/no-unused-vars': ['error', { argsIgnorePattern: '^_' }],
      // Storing a token in localStorage/sessionStorage is a security regression:
      // the access token lives in memory and the refresh token in an HttpOnly
      // cookie. This rule makes an accidental reintroduction fail the lint.
      'no-restricted-globals': [
        'error',
        {
          name: 'localStorage',
          message: 'Never persist credentials in the browser. See docs/security/data-protection.md',
        },
        {
          name: 'sessionStorage',
          message: 'Never persist credentials in the browser. See docs/security/data-protection.md',
        },
      ],
    },
  },
)
