/*
 * Jest setup: sfdx-lwc-jest resolves `lightning/*` and `c/*` but has no resolver for
 * `@salesforce/label/c.<name>`, so each label is registered as a virtual mock whose
 * value is read from the shipped Custom Labels XML. LWC tests therefore assert against
 * the same Czech text the org will render, with no literal duplicated in test code.
 */
'use strict';

const fs = require('node:fs');
const path = require('node:path');

const LABELS_PATH = path.join(
  __dirname,
  '..',
  '..',
  'src',
  'main',
  'default',
  'labels',
  'ValidationMessages.labels-meta.xml'
);

const NAMED_ENTITIES = { lt: '<', gt: '>', amp: '&', quot: '"', apos: "'" };
const unescapeXml = (value) =>
  value.replace(/&(lt|gt|amp|quot|apos);/g, (whole, name) => NAMED_ENTITIES[name]);

const ENTRY = /<fullName>([^<]+)<\/fullName>[\s\S]*?<value>([\s\S]*?)<\/value>/g;

const xml = fs.readFileSync(LABELS_PATH, 'utf8');
const mockLabels = {};
for (const match of xml.matchAll(ENTRY)) {
  mockLabels[match[1]] = unescapeXml(match[2]);
}

// doMock (not mock) because the module name is computed: jest.mock would be hoisted out
// of this loop before mockLabels exists.
for (const mockName of Object.keys(mockLabels)) {
  jest.doMock(`@salesforce/label/c.${mockName}`, () => ({ default: mockLabels[mockName] }), {
    virtual: true
  });
}

// Tests assert against this map instead of re-typing Czech literals.
globalThis.cstLabels = mockLabels;
