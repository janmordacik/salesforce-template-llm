---
id: KB-APEX-002
type: pattern
tags: [apex, api, signatures, collections, annotations, regex, compilation]
applies_to: [architect, developer, tester, reviewer]
status: accepted
---

# Apex API: Wrong vs. Correct

Target: API 65.0. Reference check: 2026-11-30. Snippets: NOT_COMPILED.
Accepted means the guidance was reviewed; it does not mean its examples ran in an org.

## Corrections

| Wrong | Correct | Conditions / reason | Official reference |
|---|---|---|---|
| `cache.contains(key)` | `cache.containsKey(key)` | `cache` is a non-null Apex Map; checks key presence. | [Map methods](https://developer.salesforce.com/docs/platform/apex-ref/references/apex-ref/apex-methods-system-map.html) |
| `Assert.contains(actual, expected)` | `System.Assert.isTrue(actual.contains(expected))` | Both arguments are Strings; actual must be non-null. Assert has no contains method. | [Assert methods](https://developer.salesforce.com/docs/platform/apex-ref/references/apex-ref/apex-class-system-assert.html) |
| `pattern.format(args)` | `String.format(pattern, args)` | Static call; e.g. pattern `'Item {0}'`, args `new List<String>{'A'}`. | [String format](https://developer.salesforce.com/docs/platform/apex-ref/references/apex-ref/apex-methods-system-string.html) |
| `text.split('\|')` or `text.split('.')` | `text.split('\\|')`, `text.split('\\.')`, or `text.split(Pattern.quote(delim))` | `String.split(regExp)` takes a regex, not a literal delimiter. Unescaped `\|` matches empty strings (splits into chars); `.` matches any char. Escape regex metacharacters with `\\` in Apex string literals. | [String split](https://developer.salesforce.com/docs/platform/apex-ref/references/apex-ref/apex-methods-system-string.html) |
| `text.replaceAll('.', '_')` or `Pattern.compile('\d+')` | `text.replace('.', '_')` or `Pattern.compile('\\d+')` | `replaceAll`/`replaceFirst` take regex (use `replace` for literal substrings). Apex single-quoted strings consume one backslash, so regex escapes (`\d`, `\s`, `\|`, `\.`) must be double-escaped (`\\d`, `\\s`, `\\|`, `\\.`). | [Pattern class](https://developer.salesforce.com/docs/platform/apex-ref/references/apex-ref/apex-classes-pattern-and-matcher.html) |
| `Database.queryWithBinds(soql, binds, AccessMode.UserMode)` | `Database.queryWithBinds(soql, binds, AccessLevel.USER_MODE)` | soql is String, binds is Map<String, Object>; identifiers require validation. | [Database queryWithBinds](https://developer.salesforce.com/docs/platform/apex-ref/references/apex-ref/apex-methods-system-database.html) |
| `@AuraEnabled public class SampleDto { }` | `public class SampleDto { @AuraEnabled public String name { get; set; } }` | Annotate exposed members; do not annotate the class declaration. | [AuraEnabled](https://developer.salesforce.com/docs/atlas.en-us.lightning.meta/light/controllers_server_apex_auraenabled_annotation.htm) |
| `new StringBuilder()` / `sb.append(x)` | `List<String> parts = new List<String>(); parts.add(x); String.join(parts, '')` | `StringBuilder` is a Java type and does not exist in Apex (`SEMA-TYPE-001`). | [String methods](https://developer.salesforce.com/docs/platform/apex-ref/references/apex-ref/apex-methods-system-string.html) |
| `List items` / `Map payload` (raw generics) | `List<Object> items` / `Map<String, Object> payload` | Apex forbids raw generic collections (`SEMA-TYPE-019`); always specify type arguments. | [Collections](https://developer.salesforce.com/docs/atlas.en-us.apexcode.meta/apexcode/langCon_apex_collections.htm) |
| `map.getOrDefault(k, fallback)` | `map.containsKey(k) ? map.get(k) : fallback` | Java `Map.getOrDefault` / `putIfAbsent` / `computeIfAbsent` do not exist on Apex `Map<K, V>`. | [Map methods](https://developer.salesforce.com/docs/platform/apex-ref/references/apex-ref/apex-methods-system-map.html) |

## Apply the Rule

- These are context-specific corrections, not a whitelist of allowed APIs.
- Use a known local example directly when its types, target API and use case match.
- For an unfamiliar signature, changed version, different context or compiler error, open the exact reference and check receiver, static/instance form, arguments and return type.
- References may track a newer Salesforce release. Do not infer newer defaults or availability for API 65.0; check version-specific behavior when relevant.
- If the reference is unavailable, record the unverified point rather than inventing a signature. Do not repeatedly fetch an unchanged reference.
- List an external URL in sources_used only when actually opened and used in the task.
- Compiler acceptance is a separate check: see [validation evidence](validation-evidence.md).

Search aliases: Map.contains, Map.getOrDefault, StringBuilder, raw List, raw Map, Assert.contains, String.split regex, Pattern.quote, replaceAll, AccessMode.UserMode, instance String.format, class-level @AuraEnabled.
