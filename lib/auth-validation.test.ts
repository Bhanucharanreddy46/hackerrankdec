import assert from 'node:assert/strict';
import test from 'node:test';
import { isValidEmail, mapFirebaseAuthError, validateAuthForm } from './auth-validation';

test('isValidEmail validates standard addresses and rejects malformed inputs', () => {
  assert.equal(isValidEmail('analyst@proofandpace.io'), true);
  assert.equal(isValidEmail('team+q2@agency.co.uk'), true);
  assert.equal(isValidEmail(''), false);
  assert.equal(isValidEmail('not-an-email'), false);
  assert.equal(isValidEmail('missing@tld'), false);
  assert.equal(isValidEmail('spaces in@domain.com'), false);
});

test('validateAuthForm enforces Sign In, Create Account, and Password Reset rules', () => {
  const badSignup = validateAuthForm({
    mode: 'signup',
    fullName: 'A',
    email: 'bad',
    password: 'short',
    confirmPassword: 'other',
  });
  assert.equal(badSignup.valid, false);
  assert.ok(badSignup.fieldErrors.fullName);
  assert.ok(badSignup.fieldErrors.email);
  assert.ok(badSignup.fieldErrors.password);
  assert.ok(badSignup.fieldErrors.confirmPassword);

  const okSignupThreeField = validateAuthForm({
    mode: 'signup',
    fullName: 'Maya Lin',
    email: 'maya@proofandpace.io',
    password: 'StrongPassword1!',
  });
  assert.equal(okSignupThreeField.valid, true);
  assert.equal(okSignupThreeField.summary, null);

  const okSignupWithConfirm = validateAuthForm({
    mode: 'signup',
    fullName: 'Maya Lin',
    email: 'maya@proofandpace.io',
    password: 'StrongPassword1!',
    confirmPassword: 'StrongPassword1!',
  });
  assert.equal(okSignupWithConfirm.valid, true);
  assert.equal(okSignupWithConfirm.summary, null);

  const okSignin = validateAuthForm({
    mode: 'signin',
    email: 'maya@proofandpace.io',
    password: 'password123',
  });
  assert.equal(okSignin.valid, true);

  const okReset = validateAuthForm({
    mode: 'reset',
    email: 'maya@proofandpace.io',
  });
  assert.equal(okReset.valid, true);
});

test('mapFirebaseAuthError translates Firebase Auth codes cleanly and marks user-cancelled popups silent', () => {
  const cancelled = mapFirebaseAuthError({ code: 'auth/popup-closed-by-user' });
  assert.equal(cancelled.silent, true);
  assert.equal(cancelled.tone, 'info');

  const badCreds = mapFirebaseAuthError({ code: 'auth/invalid-credential' });
  assert.equal(badCreds.tone, 'error');
  assert.match(badCreds.message, /Incorrect email or password/i);

  const inUse = mapFirebaseAuthError({ code: 'auth/email-already-in-use' });
  assert.match(inUse.message, /already exists/i);

  const notAllowed = mapFirebaseAuthError({ code: 'auth/operation-not-allowed' });
  assert.match(notAllowed.message, /Continue with Google/i);
});
