## 1. Purpose and ownership

This fictional policy describes the information classification vocabulary of ${company_name}. It is owned by ${owner_name} and is based on the company snapshot dated ${as_of_date}. The canonical rule is that information is classified public, internal, confidential, or restricted by its owner.

The categories help a reader ask the right handling questions. They are distinct from document permissions: a classification label alone neither authenticates a person nor grants access. Each generated document carries explicit audience metadata, and later retrieval services must evaluate that metadata using an authenticated identity.

## 2. Classification vocabulary

| Label | Illustrative meaning | Interpretation boundary |
| --- | --- | --- |
| Public | Material intended for an external audience | An example is not evidence that the owner actually approved release. |
| Internal | Material intended for ordinary company use | Internal does not mean approved for an external AI service or a client recipient. |
| Confidential | Material whose disclosure warrants controlled access | The external AI approval rule explicitly names confidential data. |
| Restricted | Material expected to have a narrowly defined audience | Specific handling controls require further policy facts; the name is not a complete control standard. |

These descriptions are illustrative explanations of the labels, not additional classification criteria or a newly approved handling matrix. The owner-assigned label is the canonical classification. Where ownership or the assigned label is missing, a reader needs clarification rather than a guessed classification.

## 3. Ownership and access decisions

The owner is responsible for assigning the classification under the canonical rule. The current dataset does not define a delegation process, a classification dispute board, or a timetable for decisions. An employee's job title, seniority, or application administration role should not be treated as proof of ownership.

The initial document access model has an all-employee audience and a restricted audience with explicit role, department, or individual allowlists. Those are application metadata choices for this corpus, not new canonical business policy. For a restricted audience, at least one allowlist entry must match; an empty allowlist denies access. An administrative role receives no implicit content override.

## 4. Practical interpretation examples

**Employee handbook.** The generated handbook is labeled internal and intended for all employees. That label and audience describe the handbook itself, not permission to view individual personnel records.

**Client handling reference.** The generated client handling reference is confidential and has a restricted audience. A reader must match an explicit allowlist entry. This illustrates how classification and authorization can coexist without one replacing the other.

**Unlabeled spreadsheet.** The policy supplies no automatic rule for assigning a label to a spreadsheet solely from its filename. The owner needs to resolve the classification. The absence of a label does not establish that the contents are public.

**Mixed material.** The facts do not define a formal inheritance rule for a document combining public and confidential material. A downstream assistant should flag that gap rather than invent a universal 'highest label wins' rule.

## 5. External AI and client use

When material is confidential or client data, the external AI rule requires written Security and client approval before upload. Separately, client data use is limited to the approved project purpose and applicable contract terms. Reclassifying a document should not be assumed to remove client obligations or create approvals that are absent from the record.

No cryptographic standard, device management requirement, data residency rule, or retention duration is specified by the classification fact. These may be important future policy areas, but this document does not claim that the company has already adopted them.

## 6. Access review and suspected disclosure

The canonical access-review fact calls for quarterly system-owner review and removal of access when an employee leaves. A review requirement is not evidence that a particular access review happened. An evaluation should distinguish policy retrieval from retrieval of operational evidence.

Suspected security incidents are reported immediately to Security through the internal incident channel. The dataset does not contain a real channel URL, notification deadline to regulators, or named incident responder contact information. Those details must not be invented from this policy's existence.

## 7. Canonical internal facts

${fact_blocks}

## 8. Version awareness and review

The document's metadata identifies the owning department, source facts, effective date, and synthetic generation provenance. Policy owners review policies annually and record superseded versions according to the canonical fact. A historical question needs the relevant version and date; a current label cannot be retroactively assumed to have applied to every earlier version of a record.
