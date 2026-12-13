/* Proof & Pace · Firebase Auth (Google + Email/Password) & Firestore Cloud Persistence (Web Modular SDK v11) */
import { initializeApp } from 'https://www.gstatic.com/firebasejs/11.4.0/firebase-app.js';
import {
  createUserWithEmailAndPassword,
  getAuth,
  GoogleAuthProvider,
  onAuthStateChanged,
  sendEmailVerification,
  sendPasswordResetEmail,
  signInWithEmailAndPassword,
  signInWithPopup,
  signOut,
  updateProfile,
} from 'https://www.gstatic.com/firebasejs/11.4.0/firebase-auth.js';
import {
  collection,
  deleteDoc,
  doc,
  getDoc,
  getDocFromServer,
  getDocs,
  getFirestore,
  limit,
  query,
  serverTimestamp,
  setDoc,
  updateDoc,
  where,
} from 'https://www.gstatic.com/firebasejs/11.4.0/firebase-firestore.js';

const OperationType = Object.freeze({
  CREATE: 'create',
  UPDATE: 'update',
  DELETE: 'delete',
  LIST: 'list',
  GET: 'get',
  WRITE: 'write',
});

// Synced verbatim with firebase-blueprint.json
const LIMITS = Object.freeze({
  idMax: 128,
  displayNameMax: 120,
  emailMax: 200,
  photoUrlMax: 500,
  titleMax: 140,
  goalMax: 5000,
  contextMax: 8000,
  summaryMax: 4000,
  caseIdMax: 64,
  modelMax: 64,
  personaMax: 64,
  inputPreviewMax: 1000,
  verdictSummaryMax: 2000,
  promptMax: 2000,
  responseMax: 12000,
  questionCountMin: 1,
  questionCountMax: 20,
});

const WORK_STATUSES = ['ready', 'running', 'completed', 'failed'];
const EMAIL_RE = /^[^\s@]+@[^\s@]+\.[^\s@]{2,}$/;
const SESSION_GUEST_KEY = 'proofpace_guest_mode';
const SESSION_AUTH_HINT_KEY = 'proofpace_auth_hint';

const escHtml = (s) =>
  String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function notify(msg, isError = false) {
  const toastEl = document.getElementById('toast');
  if (toastEl) {
    toastEl.classList.toggle('toast-error', Boolean(isError));
  }
  if (typeof window.toast === 'function') {
    window.toast(msg);
  }
}

function sanitizeId(raw, prefix = 'doc') {
  const cleaned = String(raw ?? '')
    .trim()
    .replace(/[^a-zA-Z0-9_-]+/g, '_')
    .replace(/^_+|_+$/g, '')
    .slice(0, LIMITS.idMax);
  return cleaned || `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`;
}

function clamp(raw, maxLen, fallback = '') {
  const s = String(raw ?? '').trim();
  return (s || fallback).slice(0, maxLen);
}

function isValidEmail(raw) {
  const value = String(raw ?? '').trim();
  return value.length >= 5 && value.length <= LIMITS.emailMax && EMAIL_RE.test(value);
}

// Mirrors lib/auth-validation.ts
function validateAuthForm(input) {
  const fieldErrors = {};
  const email = String(input.email ?? '').trim();
  const password = String(input.password ?? '');
  const confirmPassword = String(input.confirmPassword ?? '');
  const fullName = String(input.fullName ?? '').trim();

  if (input.mode === 'signup') {
    if (!fullName) {
      fieldErrors.fullName = 'Enter your full name to personalize your workspace.';
    } else if (fullName.length < 2) {
      fieldErrors.fullName = 'Full name must be at least 2 characters.';
    } else if (fullName.length > LIMITS.displayNameMax) {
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
  return { valid: firstError === null, fieldErrors, summary: firstError };
}

function mapFirebaseAuthError(err) {
  const code = String(err?.code ?? '').trim();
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
        message:
          'Email/Password sign-in is not yet enabled in Firebase Console. Use Continue with Google or enable Email/Password under Authentication > Sign-in method.',
      };
    case 'auth/user-disabled':
      return {
        tone: 'error',
        message: 'This account has been disabled. Contact your workspace administrator.',
      };
    default:
      return {
        tone: 'error',
        message: err instanceof Error ? err.message : 'Authentication failed. Please try again.',
      };
  }
}

const state = {
  app: null,
  auth: null,
  db: null,
  provider: null,
  authReady: false,
  user: null,
  config: null,
  workItems: [],
  decisionRuns: [],
  chatNotes: [],
  lastError: null,
  gateOpen: false,
  gateMode: 'signin',
  busy: false,
  exitTimer: null,
  profileMenuOpen: false,
  profileSettingsOpen: false,
  mobileNavOpen: false,
};

function isPasswordProvider(user) {
  return Boolean(user?.providerData?.some((p) => p.providerId === 'password'));
}

function canSyncFirestore(user) {
  if (!user || user.isAnonymous) return false;
  return Boolean(user.emailVerified || isPasswordProvider(user));
}

function handleFirestoreError(error, operationType, path) {
  const currentUser = state.auth?.currentUser;
  const errInfo = {
    error: error instanceof Error ? error.message : String(error),
    authInfo: {
      userId: currentUser?.uid ?? null,
      email: currentUser?.email ?? null,
      emailVerified: currentUser?.emailVerified ?? null,
      isAnonymous: currentUser?.isAnonymous ?? null,
      tenantId: currentUser?.tenantId ?? null,
      providerInfo:
        currentUser?.providerData?.map((p) => ({
          providerId: p.providerId,
          email: p.email,
        })) || [],
    },
    operationType,
    path,
  };
  const serialized = JSON.stringify(errInfo);
  console.error('Firestore Error: ', serialized);
  state.lastError = errInfo;
  if (errInfo.error.includes('Quota exceeded')) {
    notify('Cloud database daily free-tier quota reached. Quota resets at midnight Pacific.', true);
  }
  throw new Error(serialized);
}

async function testConnection() {
  if (!state.db) return;
  try {
    await getDocFromServer(doc(state.db, 'test', 'connection'));
  } catch (error) {
    if (error instanceof Error && error.message.includes('the client is offline')) {
      console.error('Please check your Firebase configuration.');
    }
  }
}

async function syncUserProfile(user, explicitDisplayName) {
  if (!state.db || !canSyncFirestore(user)) return;
  const uid = String(user.uid || '').trim();
  if (!uid) return;
  const path = `users/${uid}`;
  const ref = doc(state.db, 'users', uid);
  const displayName = clamp(
    explicitDisplayName || user.displayName || user.email?.split('@')[0] || 'Proof & Pace User',
    LIMITS.displayNameMax,
    'User',
  );
  const email = clamp(user.email || '', LIMITS.emailMax);
  const photoURL = clamp(user.photoURL || '', LIMITS.photoUrlMax);
  if (email.length < 3) return;

  let snap;
  try {
    snap = await getDoc(ref);
  } catch (error) {
    try {
      handleFirestoreError(error, OperationType.GET, path);
    } catch {
      // Logged in structured FirestoreErrorInfo format
    }
    return;
  }

  if (!snap.exists()) {
    const payload = {
      uid,
      displayName,
      email,
      createdAt: serverTimestamp(),
      updatedAt: serverTimestamp(),
    };
    if (photoURL) payload.photoURL = photoURL;
    try {
      await setDoc(ref, payload);
    } catch (error) {
      try {
        handleFirestoreError(error, OperationType.CREATE, path);
      } catch {
        // Logged in structured FirestoreErrorInfo format
      }
    }
    return;
  }

  const existing = snap.data() || {};
  const changed =
    existing.displayName !== displayName ||
    existing.email !== email ||
    (photoURL && existing.photoURL !== photoURL);
  if (changed) {
    const update = {
      displayName,
      email,
      updatedAt: serverTimestamp(),
    };
    if (photoURL) update.photoURL = photoURL;
    try {
      await updateDoc(ref, update);
    } catch (error) {
      try {
        handleFirestoreError(error, OperationType.UPDATE, path);
      } catch {
        // Logged in structured FirestoreErrorInfo format
      }
    }
  }
}

function sortByNewest(rows) {
  return [...rows].sort((a, b) => {
    const ta = a.updatedAt?.toMillis?.() || a.createdAt?.toMillis?.() || 0;
    const tb = b.updatedAt?.toMillis?.() || b.createdAt?.toMillis?.() || 0;
    return tb - ta;
  });
}

async function loadCloudCollections() {
  if (!state.authReady || !state.user || !state.db || !canSyncFirestore(state.user)) return;
  const uid = state.user.uid;

  // Bounded one-time reads (limit 25) aligned with allow list: resource.data.ownerId == request.auth.uid
  const loadCol = async (colName) => {
    try {
      const q = query(collection(state.db, colName), where('ownerId', '==', uid), limit(25));
      const snap = await getDocs(q);
      return sortByNewest(snap.docs.map((d) => ({ id: d.id, ...d.data() })));
    } catch (error) {
      try {
        handleFirestoreError(error, OperationType.LIST, colName);
      } catch {
        return [];
      }
    }
  };

  const [workItems, decisionRuns, chatNotes] = await Promise.all([
    loadCol('work_items'),
    loadCol('decision_runs'),
    loadCol('chat_notes'),
  ]);

  state.workItems = workItems;
  state.decisionRuns = decisionRuns;
  state.chatNotes = chatNotes;
  renderCloudPanels();
}

async function saveWorkItemToCloud(rawItem) {
  if (!state.authReady || !state.user || !state.db) {
    openAuthGate('signin');
    return null;
  }
  const uid = state.user.uid;
  const localWorkId = sanitizeId(rawItem.localWorkId || rawItem.work_id || rawItem.id || `work_${Date.now()}`, 'work');
  const docId = sanitizeId(`${uid.slice(0, 12)}_${localWorkId}`, 'work');
  const docPath = `work_items/${docId}`;
  const ref = doc(state.db, 'work_items', docId);

  const rawStatus = String(rawItem.status || 'ready');
  const status = WORK_STATUSES.includes(rawStatus) ? rawStatus : 'ready';
  const title = clamp(rawItem.title, LIMITS.titleMax, 'Untitled workroom task');
  const goal = clamp(rawItem.goal, LIMITS.goalMax, 'Review campaign evidence and guardrails.');
  const context = clamp(rawItem.context || '', LIMITS.contextMax, '');
  const summary = clamp(rawItem.summary || '', LIMITS.summaryMax, '');
  const sourceCaseId = rawItem.sourceCaseId
    ? String(rawItem.sourceCaseId).trim().replace(/[^a-zA-Z0-9_-]+/g, '_').slice(0, LIMITS.caseIdMax)
    : '';

  let existingSnap;
  try {
    existingSnap = await getDoc(ref);
  } catch (error) {
    try {
      handleFirestoreError(error, OperationType.GET, docPath);
    } catch {
      notify('Could not read workroom task from cloud database.', true);
      return null;
    }
  }

  try {
    if (!existingSnap.exists()) {
      const payload = {
        ownerId: uid,
        localWorkId,
        title,
        goal,
        context,
        status,
        summary,
        createdAt: serverTimestamp(),
        updatedAt: serverTimestamp(),
      };
      if (sourceCaseId) payload.sourceCaseId = sourceCaseId;
      await setDoc(ref, payload);
    } else {
      const existingData = existingSnap.data() || {};
      if (existingData.status === 'completed') {
        notify('Completed cloud task is locked for audit integrity.');
        return docId;
      }
      await updateDoc(ref, {
        title,
        goal,
        context,
        summary,
        updatedAt: serverTimestamp(),
      });
    }
    notify('Saved workroom task to cloud database.');
    await loadCloudCollections();
    return docId;
  } catch (error) {
    const op = existingSnap.exists() ? OperationType.UPDATE : OperationType.CREATE;
    try {
      handleFirestoreError(error, op, docPath);
    } catch {
      notify('Could not save workroom task to cloud database.', true);
      return null;
    }
  }
}

async function deleteCloudDoc(colName, docId) {
  if (!state.authReady || !state.user || !state.db) return;
  const cleanId = sanitizeId(docId);
  const path = `${colName}/${cleanId}`;
  try {
    await deleteDoc(doc(state.db, colName, cleanId));
    notify('Removed saved item from cloud database.');
    await loadCloudCollections();
  } catch (error) {
    try {
      handleFirestoreError(error, OperationType.DELETE, path);
    } catch {
      notify('Could not remove cloud item.', true);
    }
  }
}

async function saveDecisionRunToCloud(rawRun) {
  if (!state.authReady || !state.user || !state.db) {
    openAuthGate('signin');
    return null;
  }
  const uid = state.user.uid;
  const runId = sanitizeId(`dec_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`, 'dec');
  const path = `decision_runs/${runId}`;
  const rawCount = Math.round(Number(rawRun.questionCount || 1));
  const questionCount = Math.min(LIMITS.questionCountMax, Math.max(LIMITS.questionCountMin, Number.isFinite(rawCount) ? rawCount : 1));

  const payload = {
    ownerId: uid,
    caseId: sanitizeId(rawRun.caseId || 'custom', 'custom').slice(0, LIMITS.caseIdMax),
    model: clamp(rawRun.model || 'gemini-decision-1', LIMITS.modelMax, 'gemini-decision-1'),
    inputPreview: clamp(rawRun.inputPreview, LIMITS.inputPreviewMax, 'Manual campaign evidence'),
    verdictSummary: clamp(rawRun.verdictSummary, LIMITS.verdictSummaryMax, 'Evaluated'),
    questionCount,
    createdAt: serverTimestamp(),
  };

  try {
    await setDoc(doc(state.db, 'decision_runs', runId), payload);
    notify('Saved calibrated decision run to cloud database.');
    await loadCloudCollections();
    return runId;
  } catch (error) {
    try {
      handleFirestoreError(error, OperationType.CREATE, path);
    } catch {
      notify('Could not save decision run to cloud database.', true);
      return null;
    }
  }
}

async function saveChatNoteToCloud(rawNote) {
  if (!state.authReady || !state.user || !state.db) {
    openAuthGate('signin');
    return null;
  }
  const uid = state.user.uid;
  const noteId = sanitizeId(`note_${Date.now()}_${Math.random().toString(36).slice(2, 7)}`, 'note');
  const path = `chat_notes/${noteId}`;

  const payload = {
    ownerId: uid,
    model: clamp(rawNote.model || 'gemini-4-hydrogen', LIMITS.modelMax, 'gemini-4-hydrogen'),
    persona: clamp(rawNote.persona || 'strategist', LIMITS.personaMax, 'strategist'),
    prompt: clamp(rawNote.prompt, LIMITS.promptMax, 'Strategist inquiry'),
    response: clamp(rawNote.response, LIMITS.responseMax, 'No response captured'),
    createdAt: serverTimestamp(),
  };

  try {
    await setDoc(doc(state.db, 'chat_notes', noteId), payload);
    notify('Saved strategist insight to cloud database.');
    await loadCloudCollections();
    return noteId;
  } catch (error) {
    try {
      handleFirestoreError(error, OperationType.CREATE, path);
    } catch {
      notify('Could not save strategist insight.', true);
      return null;
    }
  }
}

// =========================================================================
// Full-Screen Login & Sign-Up Experience Controller
// =========================================================================

function setAuthAlert(tone, message) {
  const el = document.getElementById('authAlert');
  if (!el) return;
  if (!message) {
    el.hidden = true;
    el.innerHTML = '';
    el.className = 'auth-alert';
    return;
  }
  const isErr = tone === 'error';
  el.className = `auth-alert ${isErr ? 'auth-alert--error' : 'auth-alert--success'}`;
  el.innerHTML = `<span class="auth-alert-icon" aria-hidden="true">${isErr ? '!' : '✓'}</span><span>${escHtml(message)}</span>`;
  el.hidden = false;
}

function clearFieldErrors() {
  const fields = [
    ['authFullName', 'authFullNameError'],
    ['authEmail', 'authEmailError'],
    ['authPassword', 'authPasswordError'],
    ['authConfirmPassword', 'authConfirmPasswordError'],
  ];
  fields.forEach(([inputId, errId]) => {
    const inp = document.getElementById(inputId);
    const err = document.getElementById(errId);
    if (inp) inp.removeAttribute('aria-invalid');
    if (err) err.textContent = '';
  });
}

function applyFieldErrors(fieldErrors) {
  const map = {
    fullName: ['authFullName', 'authFullNameError'],
    email: ['authEmail', 'authEmailError'],
    password: ['authPassword', 'authPasswordError'],
    confirmPassword: ['authConfirmPassword', 'authConfirmPasswordError'],
  };
  let firstInvalid = null;
  Object.entries(map).forEach(([key, [inputId, errId]]) => {
    const inp = document.getElementById(inputId);
    const err = document.getElementById(errId);
    const msg = fieldErrors[key] || '';
    if (inp) {
      if (msg) {
        inp.setAttribute('aria-invalid', 'true');
        if (!firstInvalid) firstInvalid = inp;
      } else {
        inp.removeAttribute('aria-invalid');
      }
    }
    if (err) err.textContent = msg;
  });
  firstInvalid?.focus();
}

function setAuthBusy(busy, source = 'submit') {
  state.busy = busy;
  const submitBtn = document.getElementById('authSubmitBtn');
  const googleBtn = document.getElementById('authGoogleBtn');
  const submitLabel = document.getElementById('authSubmitLabel');

  if (submitBtn) {
    submitBtn.disabled = busy;
    submitBtn.classList.toggle('is-loading', busy && source === 'submit');
  }
  if (googleBtn) {
    googleBtn.disabled = busy;
    googleBtn.classList.toggle('is-loading', busy && source === 'google');
  }
  if (submitLabel) {
    if (busy && source === 'submit') {
      submitLabel.textContent =
        state.gateMode === 'signup'
          ? 'Creating account…'
          : state.gateMode === 'reset'
            ? 'Sending reset link…'
            : 'Signing in…';
    } else {
      submitLabel.textContent =
        state.gateMode === 'signup'
          ? 'Create Account'
          : state.gateMode === 'reset'
            ? 'Send Reset Link'
            : 'Sign In';
    }
  }
}

function setAuthMode(mode, { updateUrl = false, clearAlert = true } = {}) {
  const normalized = mode === 'signup' || mode === 'reset' ? mode : 'signin';
  state.gateMode = normalized;

  const gate = document.getElementById('authGate');
  if (gate) gate.dataset.mode = normalized;

  const heading = document.getElementById('authHeading');
  const subtitle = document.getElementById('authSubtitle');
  const oauthWrap = document.getElementById('authOauthWrap');
  const nameField = document.getElementById('authNameField');
  const passwordField = document.getElementById('authPasswordField');
  const forgotBtn = document.getElementById('authForgotBtn');
  const resetBackWrap = document.getElementById('authResetBackWrap');
  const passwordInput = document.getElementById('authPassword');
  const switchPrompt = document.getElementById('authSwitchPrompt');
  const switchLink = document.getElementById('authSwitchLink');

  if (oauthWrap) oauthWrap.hidden = normalized === 'reset';
  if (nameField) nameField.hidden = normalized !== 'signup';
  if (passwordField) passwordField.hidden = normalized === 'reset';
  if (forgotBtn) forgotBtn.hidden = normalized !== 'signin';
  if (resetBackWrap) resetBackWrap.hidden = normalized !== 'reset';

  if (passwordInput) {
    passwordInput.autocomplete = normalized === 'signup' ? 'new-password' : 'current-password';
    passwordInput.placeholder = normalized === 'signup' ? 'At least 8 characters' : 'Enter your password';
  }

  if (heading && subtitle) {
    if (normalized === 'signup') {
      heading.textContent = 'Create an account';
      subtitle.textContent = 'Sign up to sync your Proof & Pace studio workspace';
    } else if (normalized === 'reset') {
      heading.textContent = 'Reset your password';
      subtitle.textContent = 'Enter your email and we will send a secure password reset link';
    } else {
      heading.textContent = 'Welcome back';
      subtitle.textContent = 'Sign in to access your campaigns and decision runs';
    }
  }

  if (switchPrompt && switchLink) {
    if (normalized === 'signup') {
      switchPrompt.textContent = 'Already have an account?';
      switchLink.textContent = 'Sign in';
    } else if (normalized === 'reset') {
      switchPrompt.textContent = 'Remembered your password?';
      switchLink.textContent = 'Sign in';
    } else {
      switchPrompt.textContent = "Don't have an account?";
      switchLink.textContent = 'Create an account';
    }
  }

  clearFieldErrors();
  if (clearAlert) setAuthAlert('', '');
  setAuthBusy(false);

  if (updateUrl && state.gateOpen) {
    const targetPath = normalized === 'signup' ? '/signup' : '/login';
    if (location.pathname !== targetPath) {
      history.replaceState({ authMode: normalized }, '', targetPath);
    }
  }
}

function setTermsSheetOpen(open) {
  const sheet = document.getElementById('authTermsSheet');
  if (!sheet) return;
  sheet.hidden = !open;
}

function openAuthGate(mode = 'signup', { pushRoute = false } = {}) {
  const gate = document.getElementById('authGate');
  if (!gate) return;

  closeProfileMenu();
  closeMobileNav();

  if (state.exitTimer) {
    clearTimeout(state.exitTimer);
    state.exitTimer = null;
  }

  setTermsSheetOpen(false);
  const pwdInput = document.getElementById('authPassword');
  if (pwdInput) {
    pwdInput.value = '';
    pwdInput.type = 'password';
  }
  document.querySelectorAll('[data-toggle-password]').forEach((btn) => {
    btn.setAttribute('aria-pressed', 'false');
    btn.setAttribute('aria-label', 'Show password');
  });

  state.dismissedInView = false;
  state.gateOpen = true;
  gate.classList.remove('is-exiting');
  setAuthMode(mode, { updateUrl: false, clearAlert: true });

  gate.hidden = false;
  document.body.classList.add('auth-gate-open');

  // Force reflow so staggered entrance plays cleanly
  void gate.offsetWidth;
  gate.classList.add('is-visible');

  if (pushRoute) {
    const targetPath = mode === 'signup' ? '/signup' : '/login';
    if (location.pathname !== targetPath) {
      history.pushState({ authMode: mode }, '', targetPath);
    }
  }
}

function closeAuthGate({ asGuest = false, restoreUrl = true } = {}) {
  const gate = document.getElementById('authGate');
  if (!gate) return;

  if (asGuest) {
    state.dismissedInView = true;
  }

  state.gateOpen = false;
  document.body.classList.remove('auth-gate-open');
  window.dispatchEvent(new CustomEvent('proofpace:workspace-visible'));

  if (restoreUrl && (location.pathname === '/login' || location.pathname === '/signup')) {
    history.replaceState({ page: 'overview' }, '', '/');
  }

  if (gate.hidden) return;

  const reduced = window.matchMedia && window.matchMedia('(prefers-reduced-motion: reduce)').matches;
  if (reduced) {
    gate.classList.remove('is-visible', 'is-exiting');
    gate.hidden = true;
    return;
  }

  gate.classList.add('is-exiting');
  gate.classList.remove('is-visible');
  state.exitTimer = window.setTimeout(() => {
    gate.hidden = true;
    gate.classList.remove('is-exiting');
    state.exitTimer = null;
  }, 280);
}

async function signInWithGoogle() {
  if (!state.auth || !state.provider) {
    setAuthAlert('error', 'Firebase Auth is still connecting. Please wait a moment and retry.');
    return;
  }
  setAuthAlert('', '');
  setAuthBusy(true, 'google');
  try {
    await signInWithPopup(state.auth, state.provider);
    notify('Signed in with Google · cloud sync active.');
  } catch (err) {
    const mapped = mapFirebaseAuthError(err);
    if (!mapped.silent) {
      if (state.gateOpen) {
        setAuthAlert('error', mapped.message);
      } else {
        notify(mapped.message, true);
      }
    }
  } finally {
    setAuthBusy(false);
  }
}

async function handleEmailAuthSubmit(ev) {
  ev.preventDefault();
  if (state.busy) return;
  if (!state.auth) {
    setAuthAlert('error', 'Firebase Auth is still connecting. Please wait a moment and retry.');
    return;
  }

  const fullName = document.getElementById('authFullName')?.value || '';
  const email = (document.getElementById('authEmail')?.value || '').trim();
  const password = document.getElementById('authPassword')?.value || '';

  const check = validateAuthForm({
    mode: state.gateMode,
    fullName,
    email,
    password,
  });

  if (!check.valid) {
    applyFieldErrors(check.fieldErrors);
    setAuthAlert('error', check.summary || 'Please check the highlighted fields.');
    return;
  }

  clearFieldErrors();
  setAuthAlert('', '');
  setAuthBusy(true, 'submit');

  try {
    if (state.gateMode === 'reset') {
      await sendPasswordResetEmail(state.auth, email);
      setAuthAlert(
        'success',
        `Password reset link sent to ${email}. Check your inbox and spam folder to continue.`,
      );
      notify(`Reset email sent to ${email}.`);
      return;
    }

    if (state.gateMode === 'signup') {
      const cred = await createUserWithEmailAndPassword(state.auth, email, password);
      const cleanName = clamp(fullName, LIMITS.displayNameMax, email.split('@')[0] || 'User');
      try {
        await updateProfile(cred.user, { displayName: cleanName });
      } catch {}
      void sendEmailVerification(cred.user).catch(() => {});
      await syncUserProfile(cred.user, cleanName);
      renderAuthSlot();
      notify(`Welcome, ${cleanName} · your Proof & Pace cloud workspace is ready.`);
      return;
    }

    await signInWithEmailAndPassword(state.auth, email, password);
    notify('Signed in · cloud sync active.');
  } catch (err) {
    const mapped = mapFirebaseAuthError(err);
    if (!mapped.silent) {
      setAuthAlert('error', mapped.message);
    }
  } finally {
    setAuthBusy(false);
  }
}

async function switchGoogleAccount() {
  if (!state.auth) {
    openAuthGate('signin', { pushRoute: true });
    return;
  }
  closeProfileMenu();
  const pickerProvider = new GoogleAuthProvider();
  pickerProvider.setCustomParameters({ prompt: 'select_account' });
  setAuthBusy(true, 'google');
  try {
    await signInWithPopup(state.auth, pickerProvider);
    notify('Switched account · cloud sync active.');
  } catch (err) {
    const mapped = mapFirebaseAuthError(err);
    if (!mapped.silent) {
      notify(mapped.message, true);
    }
  } finally {
    setAuthBusy(false);
  }
}

async function signOutUser() {
  if (!state.auth) return;
  closeProfileMenu();
  closeMobileNav();
  try {
    await signOut(state.auth);
    try {
      sessionStorage.removeItem(SESSION_AUTH_HINT_KEY);
      sessionStorage.removeItem(SESSION_GUEST_KEY);
    } catch {}
    state.workItems = [];
    state.decisionRuns = [];
    state.chatNotes = [];
    renderAuthSlot();
    renderCloudPanels();
    notify('Signed out.');
    openAuthGate('signin', { pushRoute: false });
  } catch (err) {
    notify(err instanceof Error ? err.message : 'Could not sign out.', true);
  }
}

function wireAuthGate() {
  const closeBtn = document.getElementById('authCloseBtn');
  const switchLink = document.getElementById('authSwitchLink');
  const forgotBtn = document.getElementById('authForgotBtn');
  const backBtn = document.getElementById('authBackToSigninBtn');
  const googleBtn = document.getElementById('authGoogleBtn');
  const form = document.getElementById('authForm');
  const termsBtn = document.getElementById('authTermsBtn');
  const termsCloseBtn = document.getElementById('authTermsCloseBtn');
  const termsDoneBtn = document.getElementById('authTermsDoneBtn');
  const termsSheet = document.getElementById('authTermsSheet');

  closeBtn?.addEventListener('click', () => {
    closeAuthGate({ asGuest: true, restoreUrl: true });
    notify('Guest preview active · sign in anytime from the top-right header to sync to cloud.');
  });

  switchLink?.addEventListener('click', () => {
    const nextMode = state.gateMode === 'signin' ? 'signup' : 'signin';
    setAuthMode(nextMode, { updateUrl: true });
  });

  forgotBtn?.addEventListener('click', () => setAuthMode('reset', { updateUrl: false }));
  backBtn?.addEventListener('click', () => setAuthMode('signin', { updateUrl: true }));
  googleBtn?.addEventListener('click', () => void signInWithGoogle());
  form?.addEventListener('submit', (ev) => void handleEmailAuthSubmit(ev));

  termsBtn?.addEventListener('click', () => setTermsSheetOpen(true));
  termsCloseBtn?.addEventListener('click', () => setTermsSheetOpen(false));
  termsDoneBtn?.addEventListener('click', () => setTermsSheetOpen(false));
  termsSheet?.addEventListener('click', (ev) => {
    if (ev.target === termsSheet) setTermsSheetOpen(false);
  });

  // Show/hide password toggles
  document.querySelectorAll('[data-toggle-password]').forEach((btn) => {
    btn.addEventListener('click', () => {
      const targetId = btn.getAttribute('data-toggle-password');
      const input = targetId ? document.getElementById(targetId) : null;
      if (!input) return;
      const showing = input.type === 'text';
      input.type = showing ? 'password' : 'text';
      btn.setAttribute('aria-pressed', String(!showing));
      btn.setAttribute('aria-label', `${showing ? 'Show' : 'Hide'} password`);
    });
  });

  // Clear inline field error on edit
  [
    ['authFullName', 'authFullNameError'],
    ['authEmail', 'authEmailError'],
    ['authPassword', 'authPasswordError'],
  ].forEach(([inputId, errId]) => {
    const inp = document.getElementById(inputId);
    inp?.addEventListener('input', () => {
      if (inp.getAttribute('aria-invalid') === 'true') {
        inp.removeAttribute('aria-invalid');
        const err = document.getElementById(errId);
        if (err) err.textContent = '';
      }
    });
  });

  // Escape closes Terms sheet first, or dismisses modal into guest preview when idle
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape' || !state.gateOpen || state.busy) return;
    const sheet = document.getElementById('authTermsSheet');
    if (sheet && !sheet.hidden) {
      setTermsSheetOpen(false);
      return;
    }
    closeAuthGate({ asGuest: true, restoreUrl: true });
  });

  // Sync with browser back/forward on /login and /signup
  window.addEventListener('popstate', () => {
    if (state.user) return;
    if (location.pathname === '/signup') {
      openAuthGate('signup', { pushRoute: false });
    } else if (location.pathname === '/login') {
      openAuthGate('signin', { pushRoute: false });
    } else if (state.gateOpen) {
      closeAuthGate({ asGuest: true, restoreUrl: false });
    }
  });
}

function closeMobileNav({ returnFocus = false } = {}) {
  const backdrop = document.getElementById('mobileNavBackdrop');
  const menuBtn = document.getElementById('mobileMenuBtn');
  state.mobileNavOpen = false;
  document.body.classList.remove('mobile-nav-open');
  if (menuBtn) menuBtn.setAttribute('aria-expanded', 'false');
  if (backdrop) {
    backdrop.classList.remove('is-open');
    backdrop.hidden = true;
  }
  if (returnFocus) menuBtn?.focus();
}

function openMobileNav() {
  closeProfileMenu();
  const backdrop = document.getElementById('mobileNavBackdrop');
  const menuBtn = document.getElementById('mobileMenuBtn');
  state.mobileNavOpen = true;
  document.body.classList.add('mobile-nav-open');
  if (menuBtn) menuBtn.setAttribute('aria-expanded', 'true');
  if (backdrop) {
    backdrop.hidden = false;
    void backdrop.offsetWidth;
    backdrop.classList.add('is-open');
  }
  document.getElementById('mobileNavCloseBtn')?.focus();
}

function toggleMobileNav() {
  if (state.mobileNavOpen) {
    closeMobileNav({ returnFocus: true });
  } else {
    openMobileNav();
  }
}

function closeProfileMenu({ returnFocus = false } = {}) {
  const panel = document.getElementById('profileMenuPanel');
  const backdrop = document.getElementById('profileMenuBackdrop');
  const trigger = document.getElementById('headerProfileBtn');
  state.profileMenuOpen = false;
  state.profileSettingsOpen = false;
  document.body.classList.remove('profile-menu-open');
  if (trigger) {
    trigger.setAttribute('aria-expanded', 'false');
    trigger.classList.remove('is-open');
  }
  if (panel) {
    panel.classList.remove('is-open');
    panel.hidden = true;
  }
  if (backdrop) {
    backdrop.classList.remove('is-open');
    backdrop.hidden = true;
  }
  if (returnFocus) trigger?.focus();
}

function renderProfileMenuContents() {
  const panel = document.getElementById('profileMenuPanel');
  if (!panel || !state.user) return;

  const name = state.user.displayName || state.user.email || 'Signed in';
  const email = state.user.email || '';
  const initials = name
    .split(/\s+/)
    .map((w) => w[0] || '')
    .join('')
    .slice(0, 2)
    .toUpperCase();
  const syncedCount = state.workItems.length + state.decisionRuns.length + state.chatNotes.length;

  panel.innerHTML = `
    <div class="profile-sheet-handle" aria-hidden="true"><span></span></div>
    <div class="profile-menu-accent" aria-hidden="true"></div>
    <div class="profile-menu-head">
      <div class="profile-menu-avatar-halo">
        ${
          state.user.photoURL
            ? `<img class="profile-menu-avatar" src="${escHtml(state.user.photoURL)}" alt="${escHtml(name)}" referrerpolicy="no-referrer">`
            : `<span class="profile-menu-avatar-fallback">${escHtml(initials || 'U')}</span>`
        }
      </div>
      <div class="profile-menu-identity">
        <strong title="${escHtml(name)}">${escHtml(name)}</strong>
        <small title="${escHtml(email)}">${escHtml(email)}</small>
        <div class="profile-sync-badge">
          <span class="profile-sync-dot" aria-hidden="true"></span>
          <span>Firebase Synced</span>
        </div>
      </div>
      <button type="button" class="profile-menu-close" id="profileMenuCloseBtn" aria-label="Close account menu">
        <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><line x1="18" y1="6" x2="6" y2="18"/><line x1="6" y1="6" x2="18" y2="18"/></svg>
      </button>
    </div>

    <div class="profile-menu-actions">
      <button type="button" class="profile-action-row" id="profileSettingsToggleBtn" aria-expanded="${state.profileSettingsOpen ? 'true' : 'false'}">
        <span class="profile-action-icon" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><circle cx="12" cy="12" r="3"/><path d="M19.4 15a1.65 1.65 0 0 0 .33 1.82l.06.06a2 2 0 1 1-2.83 2.83l-.06-.06a1.65 1.65 0 0 0-1.82-.33 1.65 1.65 0 0 0-1 1.51V21a2 2 0 1 1-4 0v-.09A1.65 1.65 0 0 0 9 19.4a1.65 1.65 0 0 0-1.82.33l-.06.06a2 2 0 1 1-2.83-2.83l.06-.06a1.65 1.65 0 0 0 .33-1.82 1.65 1.65 0 0 0-1.51-1H3a2 2 0 1 1 0-4h.09A1.65 1.65 0 0 0 4.6 9a1.65 1.65 0 0 0-.33-1.82l-.06-.06a2 2 0 1 1 2.83-2.83l.06.06a1.65 1.65 0 0 0 1.82.33H9a1.65 1.65 0 0 0 1-1.51V3a2 2 0 1 1 4 0v.09a1.65 1.65 0 0 0 1 1.51 1.65 1.65 0 0 0 1.82-.33l.06-.06a2 2 0 1 1 2.83 2.83l-.06.06a1.65 1.65 0 0 0-.33 1.82V9c.26.6.85 1 1.51 1H21a2 2 0 1 1 0 4h-.09a1.65 1.65 0 0 0-1.51 1Z"/></svg>
        </span>
        <span class="profile-action-copy">
          <strong>Workspace Settings</strong>
          <small>${syncedCount} cloud ${syncedCount === 1 ? 'record' : 'records'} synced</small>
        </span>
        <svg class="profile-action-caret ${state.profileSettingsOpen ? 'is-open' : ''}" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>
      </button>

      <div class="profile-settings-drawer" id="profileSettingsDrawer" ${state.profileSettingsOpen ? '' : 'hidden'}>
        <div class="profile-sync-stats">
          <div><span>Workroom</span><b>${state.workItems.length}</b></div>
          <div><span>Decisions</span><b>${state.decisionRuns.length}</b></div>
          <div><span>Chat notes</span><b>${state.chatNotes.length}</b></div>
        </div>
        <button type="button" class="profile-refresh-btn" id="profileRefreshSyncBtn">Refresh cloud sync</button>
      </div>

      <button type="button" class="profile-action-row" id="profileSwitchAccountBtn">
        <span class="profile-action-icon" aria-hidden="true">
          <svg viewBox="0 0 24 24" width="16" height="16" fill="none" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>
        </span>
        <span class="profile-action-copy">
          <strong>Switch Account</strong>
          <small>Choose another Google or studio account</small>
        </span>
      </button>
    </div>

    <div class="profile-menu-foot">
      <button type="button" class="profile-signout-pill" id="googleSignOutBtn">
        <svg viewBox="0 0 24 24" width="15" height="15" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/><polyline points="16 17 21 12 16 7"/><line x1="21" y1="12" x2="9" y2="12"/></svg>
        <span>Sign out</span>
      </button>
    </div>
  `;

  document.getElementById('profileMenuCloseBtn')?.addEventListener('click', () => closeProfileMenu({ returnFocus: true }));
  document.getElementById('profileSettingsToggleBtn')?.addEventListener('click', () => {
    state.profileSettingsOpen = !state.profileSettingsOpen;
    renderProfileMenuContents();
  });
  document.getElementById('profileRefreshSyncBtn')?.addEventListener('click', async () => {
    await loadCloudCollections();
    renderProfileMenuContents();
    notify('Workspace cloud records refreshed.');
  });
  document.getElementById('profileSwitchAccountBtn')?.addEventListener('click', () => void switchGoogleAccount());
  document.getElementById('googleSignOutBtn')?.addEventListener('click', () => void signOutUser());
}

function openProfileMenu() {
  if (!state.user) {
    openAuthGate('signin', { pushRoute: true });
    return;
  }
  closeMobileNav();
  const panel = document.getElementById('profileMenuPanel');
  const backdrop = document.getElementById('profileMenuBackdrop');
  const trigger = document.getElementById('headerProfileBtn');
  if (!panel) return;

  state.profileMenuOpen = true;
  renderProfileMenuContents();
  document.body.classList.add('profile-menu-open');
  if (trigger) {
    trigger.setAttribute('aria-expanded', 'true');
    trigger.classList.add('is-open');
  }
  if (backdrop) {
    backdrop.hidden = false;
    void backdrop.offsetWidth;
    backdrop.classList.add('is-open');
  }
  panel.hidden = false;
  void panel.offsetWidth;
  panel.classList.add('is-open');
}

function toggleProfileMenu() {
  if (state.profileMenuOpen) {
    closeProfileMenu({ returnFocus: true });
  } else {
    openProfileMenu();
  }
}

function wireResponsiveShell() {
  const menuBtn = document.getElementById('mobileMenuBtn');
  const closeBtn = document.getElementById('mobileNavCloseBtn');
  const navBackdrop = document.getElementById('mobileNavBackdrop');
  const profileBackdrop = document.getElementById('profileMenuBackdrop');

  menuBtn?.addEventListener('click', () => toggleMobileNav());
  closeBtn?.addEventListener('click', () => closeMobileNav({ returnFocus: true }));
  navBackdrop?.addEventListener('click', () => closeMobileNav({ returnFocus: false }));
  profileBackdrop?.addEventListener('click', () => closeProfileMenu({ returnFocus: false }));

  // Close desktop profile popover on outside click
  document.addEventListener('click', (ev) => {
    if (!state.profileMenuOpen) return;
    const target = ev.target instanceof Element ? ev.target : null;
    if (!target) return;
    if (target.closest('#profileMenuPanel') || target.closest('#firebaseAuthSlot')) return;
    closeProfileMenu({ returnFocus: false });
  });

  // Escape key closes active profile menu or mobile nav drawer
  document.addEventListener('keydown', (ev) => {
    if (ev.key !== 'Escape' || state.gateOpen) return;
    if (state.profileMenuOpen) {
      closeProfileMenu({ returnFocus: true });
      return;
    }
    if (state.mobileNavOpen) {
      closeMobileNav({ returnFocus: true });
    }
  });

  // Automatically close mobile drawer when resizing up to tablet/desktop
  window.addEventListener('resize', () => {
    if (window.innerWidth >= 768 && state.mobileNavOpen) {
      closeMobileNav({ returnFocus: false });
    }
  });
}

function renderAuthSlot() {
  const slot = document.getElementById('firebaseAuthSlot');
  if (!slot) return;

  if (!state.authReady) {
    slot.innerHTML = `<span class="header-auth-loading" aria-live="polite">Syncing…</span>`;
    return;
  }

  if (!state.user) {
    closeProfileMenu();
    slot.innerHTML = `
      <button type="button" class="header-signin-btn" id="headerSignInBtn">
        <span>Sign In</span>
      </button>
    `;
    document.getElementById('headerSignInBtn')?.addEventListener('click', () => {
      closeMobileNav();
      openAuthGate('signin', { pushRoute: true });
    });
    return;
  }

  const name = state.user.displayName || state.user.email || 'Signed in';
  const initials = name
    .split(/\s+/)
    .map((w) => w[0] || '')
    .join('')
    .slice(0, 2)
    .toUpperCase();

  slot.innerHTML = `
    <button
      type="button"
      class="header-profile-chip ${state.profileMenuOpen ? 'is-open' : ''}"
      id="headerProfileBtn"
      aria-haspopup="dialog"
      aria-expanded="${state.profileMenuOpen ? 'true' : 'false'}"
      aria-controls="profileMenuPanel"
      aria-label="Open account menu for ${escHtml(name)}"
    >
      <span class="header-avatar-ring">
        ${
          state.user.photoURL
            ? `<img class="header-avatar" src="${escHtml(state.user.photoURL)}" alt="" referrerpolicy="no-referrer">`
            : `<span class="header-avatar-fallback">${escHtml(initials || 'U')}</span>`
        }
      </span>
      <span class="header-profile-name">${escHtml(name)}</span>
      <svg class="header-profile-chevron" viewBox="0 0 24 24" width="14" height="14" fill="none" stroke="currentColor" stroke-width="2.2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><polyline points="6 9 12 15 18 9"/></svg>
    </button>
  `;
  document.getElementById('headerProfileBtn')?.addEventListener('click', () => toggleProfileMenu());
  if (state.profileMenuOpen) {
    renderProfileMenuContents();
  }
}

function renderCloudPanels() {
  // 1. Workroom cloud saved tasks
  const workHost = document.getElementById('cloudWorkItemsList');
  const workCount = document.getElementById('cloudWorkCount');
  const saveWorkBtn = document.getElementById('saveWorkroomCloudBtn');
  if (saveWorkBtn) {
    saveWorkBtn.disabled = false;
    saveWorkBtn.textContent = state.user ? 'Save form to cloud' : 'Sign in to save to cloud';
  }
  if (workCount) workCount.textContent = String(state.workItems.length);
  if (workHost) {
    if (!state.user) {
      workHost.innerHTML = `<div class="worklist-empty">Sign in with Google or email to sync workroom tasks across sessions.</div>`;
    } else if (!state.workItems.length) {
      workHost.innerHTML = `<div class="worklist-empty">No cloud tasks saved yet. Click "Save form to cloud" to persist your current task.</div>`;
    } else {
      workHost.innerHTML = state.workItems
        .map(
          (item) => `
          <div class="cloud-item-row">
            <div class="cloud-item-main">
              <strong>${escHtml(item.title)}</strong>
              <small>${escHtml(item.status)}${item.sourceCaseId ? ` · ${escHtml(item.sourceCaseId)}` : ''} · ${escHtml((item.goal || '').slice(0, 90))}</small>
            </div>
            <div class="cloud-item-actions">
              <button type="button" class="btn" data-cloud-load-work="${escHtml(item.id)}">Load</button>
              <button type="button" class="layer-btn" title="Delete cloud task" data-cloud-del-work="${escHtml(item.id)}">×</button>
            </div>
          </div>`,
        )
        .join('');
      workHost.querySelectorAll('[data-cloud-load-work]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const found = state.workItems.find((x) => x.id === btn.getAttribute('data-cloud-load-work'));
          if (!found) return;
          const titleEl = document.getElementById('workTitle');
          const msgEl = document.getElementById('workMessage');
          const ctxEl = document.getElementById('workContext');
          if (titleEl) titleEl.value = found.title || '';
          if (msgEl) msgEl.value = found.goal || '';
          if (ctxEl) ctxEl.value = found.context || '';
          notify(`Loaded "${found.title}" into the Workroom form.`);
        });
      });
      workHost.querySelectorAll('[data-cloud-del-work]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const id = btn.getAttribute('data-cloud-del-work');
          if (id) void deleteCloudDoc('work_items', id);
        });
      });
    }
  }

  // 2. Decision Engine saved runs
  const decHost = document.getElementById('cloudDecisionsList');
  const decCount = document.getElementById('cloudDecisionsCount');
  if (decCount) decCount.textContent = String(state.decisionRuns.length);
  if (decHost) {
    if (!state.user) {
      decHost.innerHTML = `<div class="worklist-empty">Sign in to save calibrated decision runs to your cloud archive.</div>`;
    } else if (!state.decisionRuns.length) {
      decHost.innerHTML = `<div class="worklist-empty">Run an evaluation above and click "Save run to cloud" to archive results.</div>`;
    } else {
      decHost.innerHTML = state.decisionRuns
        .map(
          (run) => `
          <div class="cloud-item-row">
            <div class="cloud-item-main">
              <strong>${escHtml(run.caseId)} · ${escHtml(run.questionCount)} checks</strong>
              <small>${escHtml(run.verdictSummary)}</small>
            </div>
            <div class="cloud-item-actions">
              <button type="button" class="layer-btn" title="Delete saved run" data-cloud-del-dec="${escHtml(run.id)}">×</button>
            </div>
          </div>`,
        )
        .join('');
      decHost.querySelectorAll('[data-cloud-del-dec]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const id = btn.getAttribute('data-cloud-del-dec');
          if (id) void deleteCloudDoc('decision_runs', id);
        });
      });
    }
  }

  // 3. Gemini Chat saved notes
  const chatHost = document.getElementById('cloudChatNotesList');
  const chatCount = document.getElementById('cloudChatNotesCount');
  if (chatCount) chatCount.textContent = String(state.chatNotes.length);
  if (chatHost) {
    if (!state.user) {
      chatHost.innerHTML = `<div class="worklist-empty">Sign in to bookmark strategist Q&amp;A responses across sessions.</div>`;
    } else if (!state.chatNotes.length) {
      chatHost.innerHTML = `<div class="worklist-empty">No saved strategist notes yet. Click "Save latest reply" after chatting.</div>`;
    } else {
      chatHost.innerHTML = state.chatNotes
        .map(
          (note) => `
          <div class="cloud-item-row">
            <div class="cloud-item-main">
              <strong>${escHtml((note.prompt || '').slice(0, 80))}</strong>
              <small>${escHtml(note.model)} · ${escHtml((note.response || '').slice(0, 120))}</small>
            </div>
            <div class="cloud-item-actions">
              <button type="button" class="layer-btn" title="Delete saved note" data-cloud-del-note="${escHtml(note.id)}">×</button>
            </div>
          </div>`,
        )
        .join('');
      chatHost.querySelectorAll('[data-cloud-del-note]').forEach((btn) => {
        btn.addEventListener('click', () => {
          const id = btn.getAttribute('data-cloud-del-note');
          if (id) void deleteCloudDoc('chat_notes', id);
        });
      });
    }
  }
}

function wireCloudButtons() {
  document.getElementById('saveWorkroomCloudBtn')?.addEventListener('click', () => {
    if (!state.user) {
      openAuthGate('signin', { pushRoute: true });
      return;
    }
    const title = document.getElementById('workTitle')?.value || '';
    const goal = document.getElementById('workMessage')?.value || '';
    const context = document.getElementById('workContext')?.value || '';
    void saveWorkItemToCloud({
      localWorkId: `form_${sanitizeId(title.slice(0, 24), 'task')}_${Date.now().toString(36)}`,
      title,
      goal,
      context,
      status: 'ready',
      summary: 'Saved directly from Proof & Pace AI Workroom.',
    });
  });

  document.getElementById('saveDecisionCloudBtn')?.addEventListener('click', () => {
    if (!state.user) {
      openAuthGate('signin', { pushRoute: true });
      return;
    }
    const latest = window.__proofPaceLastDecision;
    if (!latest) {
      notify('Run an evaluation first before saving to cloud.');
      return;
    }
    void saveDecisionRunToCloud(latest);
  });

  document.getElementById('saveChatNoteCloudBtn')?.addEventListener('click', () => {
    if (!state.user) {
      openAuthGate('signin', { pushRoute: true });
      return;
    }
    const latest = window.__proofPaceLastChatTurn;
    if (!latest) {
      notify('Send a message to Gemini Chat first before saving.');
      return;
    }
    void saveChatNoteToCloud(latest);
  });
}

function applyInitialAuthRouting() {
  const path = location.pathname;
  let hasAuthHint = false;
  try {
    hasAuthHint = sessionStorage.getItem(SESSION_AUTH_HINT_KEY) === '1';
  } catch {}

  if (path === '/login') {
    openAuthGate('signin', { pushRoute: false });
    return;
  }
  if (path === '/signup') {
    openAuthGate('signup', { pushRoute: false });
    return;
  }
  // If user is already known authenticated in this session, enter workspace smoothly
  if (hasAuthHint) {
    closeAuthGate({ asGuest: false, restoreUrl: false });
    return;
  }
  // Always open the split-screen Create Account / Login screen first when opening the website URL
  openAuthGate('signup', { pushRoute: false });
}

async function bootFirebaseCloud() {
  wireAuthGate();
  wireResponsiveShell();
  applyInitialAuthRouting();
  renderAuthSlot();
  renderCloudPanels();
  wireCloudButtons();

  try {
    const res = await fetch('/firebase-applet-config.json', { cache: 'no-store' });
    if (!res.ok) return;
    const cfg = await res.json();
    if (!cfg?.projectId || cfg.projectId === 'remixed-project-id') return;

    state.config = cfg;
    state.app = initializeApp(cfg);
    // CRITICAL: Pass cfg.firestoreDatabaseId explicitly (never default to '(default)')
    state.db = getFirestore(state.app, cfg.firestoreDatabaseId);
    state.auth = getAuth(state.app);
    state.provider = new GoogleAuthProvider();

    void testConnection();

    onAuthStateChanged(state.auth, async (user) => {
      state.user = user;
      state.authReady = true;
      renderAuthSlot();
      if (user) {
        try {
          sessionStorage.setItem(SESSION_AUTH_HINT_KEY, '1');
          sessionStorage.removeItem(SESSION_GUEST_KEY);
        } catch {}
        closeAuthGate({ asGuest: false, restoreUrl: true });
        try {
          await user.getIdToken();
        } catch {}
        await syncUserProfile(user);
        await loadCloudCollections();
      } else {
        try {
          sessionStorage.removeItem(SESSION_AUTH_HINT_KEY);
        } catch {}
        state.workItems = [];
        state.decisionRuns = [];
        state.chatNotes = [];
        renderCloudPanels();

        const path = location.pathname;
        if (path === '/login') {
          if (!state.gateOpen) openAuthGate('signin', { pushRoute: false });
        } else if (path === '/signup') {
          if (!state.gateOpen) openAuthGate('signup', { pushRoute: false });
        } else if (!state.dismissedInView) {
          if (!state.gateOpen) openAuthGate('signup', { pushRoute: false });
        }
      }
    });
  } catch (err) {
    console.error('Firebase initialization error:', err);
  }
}

window.closeMobileNav = closeMobileNav;
window.openMobileNav = openMobileNav;

window.ProofPaceCloud = {
  openAuthGate,
  closeAuthGate,
  setAuthMode,
  openProfileMenu,
  closeProfileMenu,
  openMobileNav,
  closeMobileNav,
  signInWithGoogle,
  switchGoogleAccount,
  signOutGoogle: signOutUser,
  signOutUser,
  saveWorkItemToCloud,
  saveDecisionRunToCloud,
  saveChatNoteToCloud,
  loadCloudCollections,
  isSignedIn: () => Boolean(state.authReady && state.user),
};

if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', () => void bootFirebaseCloud());
} else {
  void bootFirebaseCloud();
}
