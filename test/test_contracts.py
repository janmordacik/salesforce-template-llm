#!/usr/bin/env python3
"""Unit and integration tests for scripts/validate-sfdx-and-contracts.py (Layer A + Layer B tsc)."""

from __future__ import annotations

import importlib.util
import json
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = Path(__file__).resolve().parent.parent
SCRIPTS_DIR = ROOT / "scripts"


def _load_validator():
    spec = importlib.util.spec_from_file_location(
        "validate_sfdx_and_contracts",
        SCRIPTS_DIR / "validate-sfdx-and-contracts.py",
    )
    assert spec and spec.loader
    mod = importlib.util.module_from_spec(spec)
    sys.modules[spec.name] = mod
    spec.loader.exec_module(mod)
    return mod


vmod = _load_validator()


class ApexContractValidatorTests(unittest.TestCase):
    def _write(self, base: Path, rel: str, content: str) -> Path:
        p = base / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(content, encoding="utf-8")
        return p

    def test_recursive_aura_enabled_dto_graph_catches_missing_inner_and_list_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            classes = root / "src/main/default/classes"
            self._write(
                classes,
                "SampleApiTypes.cls",
                """
                public with sharing class SampleApiTypes {
                    public static final String IGNORED_CONST = 'X';
                    public class PartyEntry {
                        @AuraEnabled public Long cuid;
                        public Integer typeOfRelation;
                        private String internalNote;
                        public static final Integer LIMIT_MAX = 10;
                    }
                    public class PersonInfo {
                        @AuraEnabled public String name;
                        public String surname;
                    }
                    public class SampleRes {
                        @AuraEnabled public PersonInfo person;
                        @AuraEnabled public List<PartyEntry> parties;
                    }
                }
                """,
            )
            self._write(
                classes,
                "SampleController.cls",
                """
                public with sharing class SampleController {
                    @AuraEnabled
                    public static SampleApiTypes.SampleRes fetch(List<SampleApiTypes.PartyEntry> partyList) {
                        return null;
                    }
                }
                """,
            )

            model = vmod.parse_apex_model(classes_dir=classes, root=root)
            errors, notes, reachable = vmod.validate_apex_aura_graph(model, strict=True)
            self.assertEqual(notes, [])
            self.assertIn("SampleApiTypes.PartyEntry", reachable)
            self.assertIn("SampleApiTypes.PersonInfo", reachable)
            self.assertIn("SampleApiTypes.SampleRes", reachable)

            err_text = "\n".join(errors)
            self.assertIn("MISSING_AURA_ENABLED_ON_DTO_FIELD", err_text)
            self.assertIn("SampleApiTypes.PartyEntry.typeOfRelation", err_text)
            self.assertIn("SampleApiTypes.PersonInfo.surname", err_text)
            # private & static final fields must NOT be flagged
            self.assertNotIn("internalNote", err_text)
            self.assertNotIn("LIMIT_MAX", err_text)
            self.assertNotIn("IGNORED_CONST", err_text)

    def test_aura_method_outside_controller_is_blocked(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            classes = root / "src/main/default/classes"
            self._write(
                classes,
                "SampleService.cls",
                """
                public with sharing class SampleService {
                    @AuraEnabled
                    public static String ping() {
                        return 'ok';
                    }
                }
                """,
            )
            model = vmod.parse_apex_model(classes_dir=classes, root=root)
            errors, _notes, _reachable = vmod.validate_apex_aura_graph(model, strict=True)
            self.assertTrue(
                any("AURA_METHOD_OUTSIDE_CONTROLLER" in e and "SampleService.ping" in e for e in errors),
                f"Expected AURA_METHOD_OUTSIDE_CONTROLLER, got: {errors}",
            )

    def test_wire_requires_cacheable_true_and_allows_cacheable_method(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            classes = root / "src/main/default/classes"
            lwc = root / "src/main/default/lwc"
            self._write(
                classes,
                "DemoController.cls",
                """
                public with sharing class DemoController {
                    @AuraEnabled
                    public static String mutatingCall(String key) {
                        return key;
                    }
                    @AuraEnabled(cacheable=true)
                    public static String cachedCall(String key) {
                        return key;
                    }
                }
                """,
            )
            self._write(
                lwc,
                "demoComp/demoComp.js",
                """
                import { LightningElement, wire } from 'lwc';
                import mutatingCall from '@salesforce/apex/DemoController.mutatingCall';
                import cachedCall from '@salesforce/apex/DemoController.cachedCall';

                export default class DemoComp extends LightningElement {
                    @wire(mutatingCall, { key: 'a' }) wiredBad;
                    @wire(cachedCall, { key: 'b' }) wiredOk;
                }
                """,
            )
            model = vmod.parse_apex_model(classes_dir=classes, root=root)
            errors = vmod.validate_lwc_apex_contracts(model, lwc_dir=lwc, root=root)
            self.assertTrue(
                any("WIRE_REQUIRES_CACHEABLE" in e and "DemoController.mutatingCall" in e for e in errors),
                f"Expected WIRE_REQUIRES_CACHEABLE for mutatingCall, got: {errors}",
            )
            self.assertFalse(
                any("DemoController.cachedCall" in e for e in errors),
                f"Did not expect error for cacheable method: {errors}",
            )

    def test_lwc_checks_outer_inner_and_list_of_outer_inner_dto_fields(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            classes = root / "src/main/default/classes"
            lwc = root / "src/main/default/lwc"
            self._write(
                classes,
                "LegalRepApiTypes.cls",
                """
                public with sharing class LegalRepApiTypes {
                    public class PartyEntry {
                        @AuraEnabled public Long cuid;
                        @AuraEnabled public Integer typeOfRelation;
                        @AuraEnabled public Boolean isPrimary;
                    }
                    public class PrepareLegalRepRes {
                        @AuraEnabled public String status;
                    }
                }
                """,
            )
            self._write(
                classes,
                "LegalRepController.cls",
                """
                public with sharing class LegalRepController {
                    @AuraEnabled
                    public static LegalRepApiTypes.PrepareLegalRepRes prepareLegalRepresentative(
                        Long orgUnit,
                        List<LegalRepApiTypes.PartyEntry> partyList
                    ) {
                        return null;
                    }
                }
                """,
            )
            self._write(
                lwc,
                "repCmp/repCmp.js",
                """
                import prepareLegalRepresentative from '@salesforce/apex/LegalRepController.prepareLegalRepresentative';

                export async function callBad() {
                    return prepareLegalRepresentative({
                        orgUnit: 100,
                        partyList: [
                            { cuid: 1, wrongKey: 2, isPrimary: 'true' }
                        ]
                    });
                }
                """,
            )
            model = vmod.parse_apex_model(classes_dir=classes, root=root)
            errors = vmod.validate_lwc_apex_contracts(model, lwc_dir=lwc, root=root)
            err_text = "\n".join(errors)
            self.assertIn("UNKNOWN_DTO_FIELD", err_text)
            self.assertIn("wrongKey", err_text)
            self.assertIn("DTO_BOOLEAN_STRING_LITERAL", err_text)
            self.assertIn("isPrimary", err_text)

    def test_emit_typings_and_real_tsc_catch_nonexistent_response_property(self) -> None:
        tsc_bin = ROOT / "node_modules" / ".bin" / ("tsc.cmd" if shutil.which("cmd.exe") else "tsc")
        if not tsc_bin.exists():
            self.skipTest("Local tsc binary not installed in node_modules/.bin")

        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            classes = root / "src/main/default/classes"
            lwc = root / "src/main/default/lwc"
            labels = root / "src/main/default/labels"
            self._write(
                labels,
                "CustomLabels.labels-meta.xml",
                "<CustomLabels><labels><fullName>LBL_HELLO</fullName><value>Hello</value></labels></CustomLabels>",
            )
            self._write(
                classes,
                "LegalRepApiTypes.cls",
                """
                public with sharing class LegalRepApiTypes {
                    public class PartyEntry {
                        @AuraEnabled public Long cuid;
                        @AuraEnabled public Integer typeOfRelation;
                    }
                    public class PersonInfo {
                        @AuraEnabled public String name;
                        @AuraEnabled public String surname;
                    }
                    public class PrepareLegalRepRes {
                        @AuraEnabled public PersonInfo person;
                    }
                }
                """,
            )
            self._write(
                classes,
                "LegalRepController.cls",
                """
                public with sharing class LegalRepController {
                    @AuraEnabled
                    public static LegalRepApiTypes.PrepareLegalRepRes prepareLegalRepresentative(
                        Long orgUnit,
                        List<LegalRepApiTypes.PartyEntry> partyList
                    ) {
                        return null;
                    }
                }
                """,
            )
            self._write(
                lwc,
                "messageCatalog/messageCatalog.js",
                """
                /**
                 * Look up message text by code.
                 * @param {string} code
                 * @returns {string}
                 */
                export function getMessage(code) {
                    return code;
                }
                """,
            )
            bad_js = self._write(
                lwc,
                "repCard/repCard.js",
                """
                import prepareLegalRepresentative from '@salesforce/apex/LegalRepController.prepareLegalRepresentative';
                import LBL_HELLO from '@salesforce/label/c.LBL_HELLO';
                import { getMessage } from 'c/messageCatalog';

                /**
                 * Fetch representative name.
                 * @returns {Promise<string>}
                 */
                export async function loadFirstName() {
                    const res = await prepareLegalRepresentative({
                        orgUnit: 123,
                        partyList: [{ cuid: 1, typeOfRelation: 2 }]
                    });
                    return `${getMessage(LBL_HELLO)}: ${res.person.firstName}`;
                }
                """,
            )

            model = vmod.parse_apex_model(classes_dir=classes, root=root)
            errors, _notes, reachable = vmod.validate_apex_aura_graph(model, strict=True)
            self.assertEqual(errors, [])

            dts_path = root / ".sfdx/typings/lwc/apex.d.ts"
            vmod.emit_lwc_apex_typings(
                model,
                reachable,
                out_path=dts_path,
                labels_dir=labels,
                lwc_dir=lwc,
            )
            self.assertTrue(dts_path.exists())
            paths_cfg = dts_path.parent / "lwc-paths.tsconfig.json"
            self.assertTrue(paths_cfg.exists())
            paths_data = json.loads(paths_cfg.read_text(encoding="utf-8"))
            self.assertNotIn("baseUrl", paths_data.get("compilerOptions", {}))
            self.assertIn("c/messageCatalog", paths_data["compilerOptions"]["paths"])

            tsconfig = root / "tsconfig.json"
            tsconfig.write_text(
                json.dumps(
                    {
                        "extends": "./.sfdx/typings/lwc/lwc-paths.tsconfig.json",
                        "compilerOptions": {
                            "allowJs": True,
                            "checkJs": True,
                            "noEmit": True,
                            "strict": False,
                            "target": "ES2022",
                            "module": "ESNext",
                            "moduleResolution": "bundler",
                            "skipLibCheck": True,
                            "lib": ["ES2022", "DOM"],
                        },
                        "include": [
                            "src/main/default/lwc/**/*.js",
                            ".sfdx/typings/lwc/**/*.d.ts",
                        ],
                    },
                    indent=2,
                ),
                encoding="utf-8",
            )

            # 1. Reading nonexistent `res.person.firstName` MUST fail tsc (TS2339)
            proc_bad = subprocess.run(
                [str(tsc_bin), "-p", str(tsconfig)],
                cwd=str(root),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_bad.returncode, 0, "Expected tsc to fail on res.person.firstName")
            self.assertIn("firstName", proc_bad.stdout + proc_bad.stderr)
            self.assertIn("TS2339", proc_bad.stdout + proc_bad.stderr)

            # 2. Fixing to `res.person.name` with valid `c/messageCatalog` import MUST pass tsc cleanly
            bad_js.write_text(
                bad_js.read_text(encoding="utf-8").replace("res.person.firstName", "res.person.name"),
                encoding="utf-8",
            )
            proc_ok = subprocess.run(
                [str(tsc_bin), "-p", str(tsconfig)],
                cwd=str(root),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertEqual(
                proc_ok.returncode,
                0,
                f"Expected tsc to pass after fixing property name:\n{proc_ok.stdout}\n{proc_ok.stderr}",
            )

            # 3. Importing a nonexistent export from `c/messageCatalog` MUST fail tsc (TS2305)
            bad_js.write_text(
                bad_js.read_text(encoding="utf-8").replace("getMessage", "nonexistentHelper"),
                encoding="utf-8",
            )
            proc_bad_export = subprocess.run(
                [str(tsc_bin), "-p", str(tsconfig)],
                cwd=str(root),
                capture_output=True,
                text=True,
                check=False,
            )
            self.assertNotEqual(proc_bad_export.returncode, 0, "Expected tsc to fail on nonexistent c/* export")
            self.assertIn("TS2305", proc_bad_export.stdout + proc_bad_export.stderr)

    def test_forbidden_pmd_suppression_guardrail(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            classes = root / "src/main/default/classes"
            self._write(
                classes,
                "AllowedDtoTypes.cls",
                """
                @SuppressWarnings('PMD.ExcessivePublicCount, PMD.TooManyFields')
                public with sharing class AllowedDtoTypes {
                    @SuppressWarnings('PMD.FieldNamingConventions')
                    @AuraEnabled public String street_name;
                }
                """,
            )
            self._write(
                classes,
                "BadService.cls",
                """
                @SuppressWarnings('PMD.CyclomaticComplexity, PMD.CognitiveComplexity, PMD.NcssCount')
                public with sharing class BadService {
                    @SuppressWarnings('PMD.ExcessiveParameterList')
                    public static void run(Integer a, Integer b, Integer c, Integer d, Integer e) {}
                }
                """,
            )
            errors, _notes = vmod.validate_apex_static_guardrails(strict=True, classes_dir=classes, root=root)
            self.assertEqual(len(errors), 2, f"Expected exactly 2 forbidden PMD suppression errors: {errors}")
            self.assertTrue(all("APEX_FORBIDDEN_PMD_SUPPRESSION" in e and "BadService.cls" in e for e in errors))


if __name__ == "__main__":
    unittest.main()
