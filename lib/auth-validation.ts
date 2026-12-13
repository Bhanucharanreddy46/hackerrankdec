/**
 * Pure validation and Firebase Auth error-mapping helpers for Proof & Pace.
 * Shared contract mirrored in public/firebase-cloud.js and unit-tested via node:test.
 */

export type AuthMode = 'signin' | 'signup' | 'reset';

export interface AuthFormInput {
  mode: AuthMode;
  fullName?: string;
  email: string;
  password?: string;
  confirmPassword?: string;
}

export interface AuthValidationResult {
  valid: boolean;
  fieldErrors: Partial<Record<'fullName' | 'email' | 'password' | 'confirmPassword', string>>;
  summary: string | null;
}

const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;

export function isValidEmail(raw: string): boolean {
  const value = String(raw ?? '').trim();
  return value.length >= 5 && value.length <= 200 && EMAIL_RE.test(value);
}

export function validateAuthForm(input: AuthFormInput): AuthValidationResult {
  const fieldErrors: AuthValidationResult['fieldErrors'] = {};
  const email = String(input.email ?? '').trim();
  const password = String(input.password ?? '');
  const confirmPassword = String(input.confirmPassword ?? '');
  const fullName = String(input.fullName ?? '').trim();

  if (input.mode === 'signup') {
    if (!fullName) {
      fieldErrors.fullName = 'Enter your full name to personalize your workspace.';
    } else if (fullName.length < 2) {
      fieldErrors.fullName = 'Full name must be at least 2 characters.';
    } else if (fullName.length > 120) {
      fieldErrors.fullName = 'Full name must be 120 characters or fewer.';
    }
  }

  if (!email) {
    fieldErrors.email = 'Enter your email address.';
  } else if (!isValidEmail(email)) {
    fieldErrors.email = 'Enter a valid email address (for example, name@company.com).';
  }

  if (input.mode !== 'reset') {
    if (!password) {
      fieldErrors.password = 'Enter your password.';
    } else if (input.mode === 'signup' && password.length < 8) {
      fieldErrors.password = 'Password must be at least 8 characters.';
    } else if (input.mode === 'signin' && password.length < 6) {
      fieldErrors.password = 'Password must be at least 6 characters.';
    } else if (password.length > 128) {
      fieldErrors.password = 'Password must be 128 characters or fewer.';
    }
  }

  if (input.mode === 'signup' && input.confirmPassword !== undefined) {
    if (!confirmPassword) {
      fieldErrors.confirmPassword = 'Confirm your password.';
    } else if (confirmPassword !== password) {
      fieldErrors.confirmPassword = 'Passwords do not match.';
    }
  }

  const firstError = Object.values(fieldErrors)[0] ?? null;
  return {
    valid: firstError === null,
    fieldErrors,
    summary: firstError,
  };
}

export function mapFirebaseAuthError(codeOrMessage: unknown): {
  tone: 'error' | 'info';
  message: string;
  silent?: boolean;
} {
  const rawCode =
    typeof codeOrMessage === 'object' && codeOrMessage !== null && 'code' in codeOrMessage
      ? String((codeOrMessage as { code?: unknown }).code ?? '')
      : String(codeOrMessage ?? '');

  const code = rawCode.trim();

  switch (code) {
    case 'auth/popup-closed-by-user':
    case 'auth/cancelled-popup-request':
      return { tone: 'info', message: 'Google sign-in was cancelled.', silent: true };
    case 'auth/popup-blocked':
      return {
        tone: 'error',
        message: 'Your browser blocked the Google sign-in popup. Allow popups for this site and try again.',
      };
    case 'auth/invalid-email':
      return { tone: 'error', message: 'Please enter a valid email address.' };
    case 'auth/invalid-credential':
    case 'auth/wrong-password':
    case 'auth/user-not-found':
      return {
        tone: 'error',
        message: 'Incorrect email or password. Double-check your credentials or reset your password.',
      };
    case 'auth/email-already-in-use':
      return {
        tone: 'error',
        message: 'An account with this email already exists. Switch to Sign In or reset your password.',
      };
    case 'auth/weak-password':
      return {
        tone: 'error',
        message: 'Choose a stronger password with at least 8 characters.',
      };
    case 'auth/too-many-requests':
      return {
        tone: 'error',
        message: 'Too many attempts. Wait a moment and try again, or reset your password.',
      };
    case 'auth/network-request-failed':
      return {
        tone: 'error',
        message: 'Network error while reaching Firebase Auth. Check your connection and retry.',
      };
    case 'auth/operation-not-allowed':
      return {
        tone: 'error',
        message: 'Email/Password sign-in is not yet enabled in Firebase Console. Use Continue with Google or enable Email/Password under Authentication > Sign-in method.',
      };
    case 'auth/user-disabled':
      return {
        tone: 'error',
        message: 'This account has been disabled. Contact your workspace administrator.',
      };
    default: {
      const msg =
        codeOrMessage instanceof Error
          ? codeOrMessage.message
          : typeof codeOrMessage === 'string' && codeOrMessage.trim()
            ? codeOrMessage.trim()
            : 'Authentication failed. Please try again.';
      return { tone: 'error', message: msg };
    }
  }
}
