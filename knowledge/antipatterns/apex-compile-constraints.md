---
id: KB-APEX-005
type: antipattern
tags: [apex, compilation, renmy, inner-class, static, final, reserved-keyword]
applies_to: [developer, tester, reviewer]
status: accepted
---

# Antipattern: Apex language rules that break local compilation

Target: renmy validate (Free tier, API 65.0). Every Apex Completion Record **must** include `renmy validate <Class>` results — replace the old `NOT_RUN` habit.

## Rule 1 — Inner classes only one level deep

Apex allows inner classes one level deep under the outer class. Nesting two levels (`Outer.Inner.Innermost`) is rejected with `SEMA-DECL-012`.

**Don't**

```apex
public class Outer {
    public class Inner {
        public class Innermost {  // SEMA-DECL-012: nested inner class
            public String value;
        }
    }
}
```

**Do Instead**

Hoist the deepest class to one level under the outer class:

```apex
public class Outer {
    public class Inner {
        public String value;
    }
    // Hoisted to same level as Inner
    public class Innermost {
        public String value;
    }
}
```

Reference: [Apex Class Definition](https://developer.salesforce.com/docs/atlas.en-us.apexcode.meta/apexcode/apex_classes_defining.htm)

## Rule 2 — `static` members only on outer classes

`static` members inside inner classes are rejected with `SEMA-DECL-013`. Move `static` methods/fields to the outer class.

**Don't**

```apex
public class Outer {
    public class Inner {
        public static String valueOf(String s) {  // SEMA-DECL-013: static in inner class
            return s;
        }
    }
}
```

**Do Instead**

```apex
public class Outer {
    public class Inner {
        public String value;
    }
    // static method promoted to outer class
    public static String valueOf(Inner inner) {
        return inner != null ? inner.value : null;
    }
}
```

Reference: [Static and Instance Methods](https://developer.salesforce.com/docs/platform/apex-ref/references/apex-ref-apex-methods.html)

## Rule 3 — `@AuraEnabled` is not allowed on a class declaration

`@AuraEnabled` annotates properties and methods, not class declarations. Applying it to a class produces a compile error. (Partially covered by [KB-APEX-002](../patterns/apex-api-reference.md); this card consolidates all four rules.)

**Don't**

```apex
@AuraEnabled public class SampleDto { }  // compile error
```

**Do Instead**

Annotate each exposed member:

```apex
public class SampleDto {
    @AuraEnabled public String name { get; set; }
    @AuraEnabled public Integer count { get; set; }
}
```

Reference: [AuraEnabled Annotation](https://developer.salesforce.com/docs/atlas.en-us.lightning.meta/lightning/controllers_server_apex_auraenabled_annotation.htm)

## Rule 4 — `final` and reserved keywords

### `final` fields

`final` fields must be assigned in the declaration, an init block, or a constructor. Assigning in a setter is rejected with `SEMA-DECL-004`.

**Don't**

```apex
private final String responseBody;  // SEMA-DECL-004 if assigned in setter
public void setBody(String body) {
    this.responseBody = body;  // final already assigned at declaration
}
```

**Do Instead**

```apex
private String responseBody;  // remove final
public void setBody(String body) {
    this.responseBody = body;
}
```

### Reserved SOQL keywords as identifiers

Names like `like`, `where`, `from`, `select` are reserved SOQL keywords and cannot be used as local variable names (`SEMA-DECL-010`).

**Don't**

```apex
List<String> like = new List<String>();  // SEMA-DECL-010: unexpected token 'like'
```

**Do Instead**

```apex
List<String> likeClauses = new List<String>();
```

## Rule 5 — Mandatory generic type arguments (no raw `List`, `Set`, or `Map`)

Unlike Java, Apex forbids raw generic collections (`SEMA-TYPE-019`). Always parameterize `List<T>`, `Set<T>`, and `Map<K, V>`.

**Don't**

```apex
List items = new List();          // SEMA-TYPE-019: expected 1 type argument
Map payload = new Map();          // SEMA-TYPE-019: expected 2 type arguments
```

**Do Instead**

```apex
List<Object> items = new List<Object>();
Map<String, Object> payload = new Map<String, Object>();
```

## Rule 6 — Forbidden Java standard-library types (`SEMA-TYPE-001`)

Apex is not Java: Java collections, `StringBuilder`, streams, optionals, and `import` statements do not exist and fail with `SEMA-TYPE-001`.

**Don't**

```apex
import java.util.ArrayList;                  // invalid in Apex
StringBuilder sb = new StringBuilder();      // SEMA-TYPE-001: Invalid type: StringBuilder
HashMap<String, Object> m = new HashMap<>(); // SEMA-TYPE-001: Invalid type: HashMap
Object v = m.getOrDefault('k', 'fallback');  // method does not exist on Apex Map
```

**Do Instead**

```apex
List<String> parts = new List<String>{ 'a', 'b' };
String joined = String.join(parts, '');
Map<String, Object> m = new Map<String, Object>();
Object v = m.containsKey('k') ? m.get('k') : 'fallback';
```

Never use `StringBuilder`, `StringBuffer`, `ArrayList`, `HashMap`, `HashSet`, `LinkedHashMap`, `Collections`, `Arrays`, `Objects`, `Optional`, `Stream`, `Collectors`, or `import` in Apex.

## Apply the Rule

- Run `renmy validate <Class>` before marking any Apex task `DONE`.
- If renmy is unavailable, at minimum check for: one-level-deep nesting, no `static` in inner classes, no `@AuraEnabled` on class, `final` only in declaration/constructor/init block, no SOQL reserved words as identifiers, parameterized `List<T>`/`Set<T>`/`Map<K, V>`, and zero Java standard-library types (`StringBuilder`, `ArrayList`, `HashMap`, `import`).
- These rules were violated 30+ times across classes and Round 2 local-model runs before this card was expanded. Check existing classes when refactoring.

Search aliases: SEMA-DECL-012, SEMA-DECL-013, SEMA-METHOD-005, SEMA-DECL-004, SEMA-DECL-010, SEMA-TYPE-001, SEMA-TYPE-019, nested inner class, static in inner class, final field assignment, like reserved keyword, StringBuilder, raw List, raw Map, Java bleed.
