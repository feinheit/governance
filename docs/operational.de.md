# Operative Arbeit

Einiges ändert sich direkt im Tool, ohne Vorschlag:

| Was | Wer |
| --- | --- |
| Zuweisungen und Fokus ("Role Leads" auf der Rollenseite) | Circle Leads |
| Strategie des Kreises | Circle Leads |
| Metriken | Circle Leads |
| Checklisten-Punkte, Links und Notizen | alle |
| Policies einer Domain | wer die Rolle mit der Domain hat (niemand: die Circle Leads oder wer Secretary ist) |
| Einstellungen (Frist für asynchrone Vorschläge, durch Policy gewählte Rollen) | Secretary (sonst Facilitator, sonst Circle Leads) |

- Checklisten-Punkte und Metriken werden in Tactical Meetings berichtet,
  "Berichtet von" sagt von wem: vom ganzen Kreis (in seinen eigenen
  Meetings), von einer seiner Rollen, auch einem Sub-Kreis (in den
  Meetings dieses Kreises, nicht in denen des Sub-Kreises), oder vom
  Kreis in den Meetings des übergeordneten Kreises; auf der Seite einer
  Rolle nur die Rolle. Die Seite eines Kreises zeigt sie alle. Metriken bearbeiten die Circle Leads des
  Kreises, in dessen Meetings sie berichtet werden. Wie Links stehen sie
  auf Wunsch in der Geschichte, auch wenn jemand anderes sie berichtet
  ("Checklisten-Punkt verschoben", in der Geschichte beider Rollen).
- Notizen halten fest, was bei der Arbeit einer Rolle hilft, z.B. eine
  Checkliste oder wie etwas bestellt wird, in Markdown; "Links und
  Notizen" auf der Rollenseite, in beliebiger Reihenfolge, ein Klick
  klappt eine Notiz auf. Wie Links stehen sie auf Wunsch
  in der Geschichte, Mails gibt es dazu keine.
- Ein Kreis kann mehrere Circle Leads haben, alle dürfen all das. Die
  Circle Leads eines Sub-Kreises weisen die Circle Leads des
  übergeordneten Kreises zu; solange niemand einen Sub-Kreis leitet,
  leiten ihn die Circle Leads des übergeordneten Kreises (Verfassung
  1.4.2). Gewählte Rollen werden gewählt, nicht zugewiesen.
- Wer Circle Lead ist, kann nicht Circle Rep des Kreises sein (Verfassung 5.1.1). Würde die Person in der Rolle Circle Rep durch eine Zuweisung oder ihr Entfernen (auch vom übergeordneten Kreis her) Circle Lead ihres Kreises, warnt das Tool und beendet dann die Zuweisung als Circle Rep; der Kreis wählt die Rolle neu. Ein Vorschlag, der einen Kreis verschiebt, zeigt
  das vor dem Annehmen, das Deaktivieren einer Person beendet sie ohne
  Rückfrage.
- Wer eine Rolle abgeben will, wendet sich an die Circle Leads, die die
  Person entfernen, auch aus gewählten Rollen ("Entfernen" unter
  "Role Leads" auf der Rollenseite).
- Wer Secretary ist, darf im Tool alles, was die Circle Leads dürfen, damit es
  eine Stellvertretung gibt.
- Admins dürfen all das überall, und auch die Meetings aller Kreise
  leiten, z.B. im obersten Kreis, über dem es keine Circle Leads gibt.
  Buttons für das, was die Verfassung anderen überlässt, sind für Admins und für Secretary in Stellvertretung gelb ("Als Admin" oder "Als Secretary, stellvertretend für die Circle Leads" beim Darüberfahren),
  und ihre Formulare sagen es: Nur verwenden, wenn du weisst, dass es nötig
  ist. Buttons, die etwas löschen oder entfernen, sind rot und fragen
  zuerst nach.
- Wird eine Rolle zum Kreis, werden ihre Policies die des Kreises, die
  sich durch seine Governance ändern. Wird er wieder zur Rolle, bleiben
  die Policies für ihre Domains, wer die Rolle hat, ändert sie wieder,
  die anderen werden archiviert.
- Die Einstellungen setzen um, was Policies des Kreises festlegen.
  Sub-Kreise ohne eigene Frist für asynchrone Vorschläge verwenden die
  des übergeordneten Kreises, deshalb sollte die Policy, die sie
  festlegt, sagen, dass sie für alle Sub-Kreise gilt (Verfassung 5.2.1).
  Ohne Frist werden asynchrone Vorschläge erst angenommen, wenn alle
  zugestimmt haben. Das Feld zeigt, was gilt, solange es leer ist.
- Das Tool hält alle diese Änderungen fest.

Neue Personen erfassen und Personen deaktivieren, die gehen, machen die
Admins: ihre Rollen enden, ihre API-Tokens werden gelöscht, ihre
Vorschläge bleiben. Löschen lassen sich
nur Personen, die im Tool nie etwas gemacht haben (versehentlich
erfasst).
