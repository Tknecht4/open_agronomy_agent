"""Separate current host/symptom questions from reported soil-disease history.

The fields classify the user's statements and requested workflow. They never
confirm an organism, a current field observation or the accuracy of a report.
"""
from __future__ import annotations

from dataclasses import dataclass
import re

_HOST = (
    r'canola|rapeseed|mustard|brassica\w*|crucifer\w*|cole crops?|cabbage|broccoli|'
    r'cauliflower|brussels sprouts|kale|kohlrabi|radish|rutabaga|turnip|'
    r'bok choy|pak choi|arugula|camelina|collards?|chinese cabbage|rapini'
)
_OTHER_CROP = (
    r'corn|maize|soybeans?|barley|wheat|oats?|carrots?|potatoes|potato|'
    r'field peas?|peas?|lentils?|chickpeas?|alfalfa|flax|sunflowers?|rye|triticale|'
    r'sorghum|millet|faba beans?|dry beans?|beans?|sugar ?beets?|beets?|'
    r'onions?|garlic|tomatoes?|tomato|peppers?|cucumbers?|lettuce|spinach|'
    r'strawberr(?:y|ies)|blueberr(?:y|ies)|haskaps?|honeyberr(?:y|ies)|apples?|grapes?|clover'
)
_CLUBROOT_PATHOGEN_RE = re.compile(r'\b(?:clubroot|plasmodiophora(?:\s+brassicae)?)\b', re.I)
_CLUBROOT_HOST_RESTRICTION_RE = re.compile(
    r'\b(?:clubroot|plasmodiophora(?:\s+brassicae)?)\b[^.!?;]{0,120}'
    r'\b(?:only affects?|affects? only|infects? only|only infects?|is restricted to|restricted to|specific to)\b'
    r'[^.!?;]{0,90}\b(?:brassica\w*|crucifer\w*|cole crops?|canola|mustard|cabbage)\b|'
    r'\b(?:brassica\w*|crucifer\w*|cole crops?)\b[^.!?;]{0,80}\b(?:only|sole|exclusiv\w*)\b[^.!?;]{0,60}'
    r'\b(?:hosts?|susceptible|affected)\b',
    re.I,
)
_CLUBROOT_NEGATION_RE = re.compile(
    r'\b(?:clubroot|plasmodiophora(?:\s+brassicae)?)\b[^.!?;]{0,100}'
    r'\b(?:does not|doesn[\x27\u2019]t|cannot|can[\x27\u2019]t|will not|won[\x27\u2019]t|not)\b[^.!?;]{0,60}'
    r'\b(?:affect|infect|occur (?:in|on)|cause|attack|develop in)\b|'
    r'\b(?:not|cannot be|can[\x27\u2019]t be|is not|isn[\x27\u2019]t|rule(?:d)? out|unlikely to be)\b[^.!?;]{0,60}'
    r'\b(?:clubroot|plasmodiophora(?:\s+brassicae)?)\b|'
    r'\b(?:non[- ]?hosts?|not a (?:clubroot )?host|not susceptible to clubroot)\b',
    re.I,
)
_CLUBROOT_AFFIRMATIVE_DIAGNOSIS_RE = re.compile(
    r'\b(?:inspect(?:ing)?|check(?:ing)?|scout(?:ing)?|look(?:ing)?|test(?:ing)?)\s+(?:for\s+)?clubroot\b|'
    r'\b(?:indicative of|consistent with|suggests?|characteristic of|caused by|signs? of|symptoms? of|confirm(?:ing)?)\s+'
    r'(?:a\s+)?(?:clubroot|plasmodiophora(?:\s+brassicae)?)\b|'
    r'\b(?:clubroot|plasmodiophora(?:\s+brassicae)?)\s+(?:infection|galls?|clubs?|diagnosis|is (?:likely|suspected|possible|present))\b',
    re.I,
)
_CROP_CONFIRMATION_REQUEST_RE = re.compile(
    r'\b(?:confirm|identify|specify|verify|check|know|state|determine|what|which)\b[^.!?;]{0,70}'
    r'\b(?:crop(?:\s+(?:species|identity|type))?|host(?:\s+(?:crop|species))?|plant\s+species|species)\b',
    re.I,
)
_HISTORY = re.compile(r'\b(?:previous|prior|earlier|historical|history|last (?:year|season|crop)|past (?:year|season|crop))\b|\b(?:had (?:root )?galls?|roots? (?:were|had been) swollen)\b', re.I)
_CURRENT = re.compile(r'\b(?:now|currently|today|this (?:year|season|crop))\b', re.I)
_SYMPTOMS = re.compile(r'\b(?:swollen roots?|roots?\s+(?:are|look|appear)\s+(?:(?:now|currently|visibly)\s+)?swollen|(?:root )?galls?|dying patch)\b', re.I)
_DIAGNOSIS = re.compile(r'\bclubroot\s*\?|\b(?:enough to confirm|confirm (?:the )?clubroot|diagnos(?:e|ing) clubroot|is (?:this|that|it) (?:really )?clubroot|could (?:this|that|it) be clubroot)\b', re.I)
_SOIL_REQUEST = re.compile(r'\b(?:soil[- ]movement|biosecurity|hygiene|sanitation|precautions?|contain\w*|restrict\w* traffic|equipment clean\w*|clean\w* equipment|prevent\w* (?:the )?spread)\b', re.I)
_NEGATED_SYMPTOMS = re.compile(
    r"\b(?:no|without|absence of|no evidence of)\s+(?:visible\s+|current\s+|observed\s+)?(?:root\s+)?(?:galls?|swelling)\b|"
    r"\b(?:no|without)\s+(?:visible\s+)?swollen roots?\b|\broots? (?:are|look|appear) not swollen\b|"
    r"\b(?:do not|don't|does not|doesn't) (?:have|show) (?:any )?(?:root )?galls?\b|"
    r"\b(?:root )?galls? (?:are|were) (?:absent|not present)\b", re.I)


def foliar_symptoms_reported(question: str) -> bool:
    """Find affirmative current foliar reports, not a disease-name mention.

    This classifies the report, never confirms its cause or accuracy. Negated,
    historical and conditional signs cannot impose a current-lesion protocol.
    """
    sign = r"(?:lesions?|leaf spots?|spots?|necrosis|blighting)"
    for clause in re.split(r"[.!?;,]|\b(?:but|whereas|and)\b", question, flags=re.I):
        clause = clause.strip()
        history = re.search(r"\b(?:last (?:year|season)|previous|prior|historical|history)\b", clause, re.I)
        current = re.search(r"\b(?:today|now|currently)\b", clause, re.I)
        if (re.match(r"(?:if|when|unless|what|which|how|why)\b", clause, re.I)
                or history and (current is None or current.start() > history.start())):
            continue
        positive = re.sub(
            rf"\b(?:no|without|no evidence of|not seeing|have not found|haven['’]t found)\s+"
            rf"(?:(?:any|visible|new|leaf|foliar)\s+)*{sign}\b|"
            rf"\b{sign}\s+(?:(?:have|has|had)\s+)?(?:not been found|are absent|are not present|were absent)\b",
            "", clause, flags=re.I,
        )
        if re.match(
            rf"(?:(?:my|our|the|these|this)\s+)?(?:[a-z-]+\s+){{0,2}}"
            rf"(?:leaves|foliage|stems?|plants?)\s+(?:have|has|show|shows|developed|are showing|with)\s+"
            rf"(?:(?!(?:no|not|without)\b)[a-z-]+\s+){{0,4}}{sign}\b|"
            rf"(?:I|we)\s+(?:see|found|observed|noticed)\s+(?:[a-z-]+\s+){{0,4}}{sign}\b|"
            rf"(?:(?:new|dark|spreading|expanding|leaf|foliar|stem)\s+){{0,3}}{sign}\s+"
            rf"(?:are|have been)\s+(?:found|seen|observed|spreading|expanding|present)\b",
            positive, re.I,
        ):
            return True
    return False


def foliar_observation_request_kind(question: str) -> str | None:
    """Own a complete scouting/comparison task, never a diagnosis or operation.

    A disease name can identify what to watch for without requesting a disease
    program. Unknown clauses retain ordinary handling rather than disappearing.
    """
    from agronomy_agent.request_scope import has_action_directive

    text = " ".join(question.casefold().split()).strip()
    if has_action_directive(text):
        return None
    healthy_crop = r"(?:(?:my|our|the)\s+)?healthy\s+potato(?:es)?(?:\s+(?:crop|plants?))?"
    monitoring = (
        rf"how\s+(?:should|can|could|do)\s+(?:i|we)\s+(?:scout|monitor|inspect|check)\s+{healthy_crop}"
        rf"|what\s+should\s+(?:i|we)\s+look for\s+while\s+(?:scouting|monitoring)\s+{healthy_crop}"
    )
    if re.fullmatch(
        rf"(?:{monitoring})\s+for\s+(?:signs of\s+)?late blight[.!?]*", text,
    ):
        return "healthy_potato_monitoring"

    clauses = [part.strip() for part in re.split(r"[.!?;]", text) if part.strip()]
    if len(clauses) < 2:
        return None
    declaration = (
        r"(?:(?:my|our|the|these|this)\s+)?(?:[a-z-]+\s+){0,2}"
        r"(?:leaves|foliage|stems?|plants?)\s+(?:have|has|show|shows|developed|are showing|with)\s+"
        r"(?:[a-z-]+\s+){0,4}(?:lesions?|leaf spots?|spots?|necrosis|blighting)"
        r"(?:\s+(?:today|now|currently))?"
    )
    if not all(re.fullmatch(declaration, part) and foliar_symptoms_reported(part)
               for part in clauses[:-1]):
        return None
    part = r"(?:plants?|leaves|foliage|stems?|ones)"
    request = re.fullmatch(
        rf"how\s+(?:should|can|could|do)\s+(?:i|we)\s+(?:compare|inspect|examine)\s+"
        rf"(?:the\s+)?(?:affected|symptomatic|suspect)(?:\s+{part})?\s+"
        rf"(?:and|with|against|to)\s+(?:the\s+)?(?:nearby\s+|neighbouring\s+|neighboring\s+)?"
        rf"(?:apparently\s+)?(?:healthy|normal)\s+{part}"
        rf"(?:\s+for\s+(?P<target>[a-z-]+(?:\s+[a-z-]+){{0,4}}))?",
        clauses[-1],
    )
    if request is None:
        return None
    target = request.group("target") or ""
    if re.search(r"\b(?:and|or|then|also|to|if|when|unless|before|after|should|must|may|will|would|please)\b", target):
        return None
    if target and (
        not re.fullmatch(r"(?:possible|suspected|signs of)\s+[a-z-]+(?:\s+[a-z-]+){0,3}", target)
        or re.search(r"\b(?:approv\w*|authoriz\w*|permission|selection|recommend\w*|confirmed|diagnos\w*|"
                     r"treatment|fungicides?|herbicides?|insecticides?|pesticides?|spray\w*|application|"
                     r"rates?|doses?|harvest\w*|graz\w*|entry)\b", target)
    ):
        return None
    return "foliar_comparison"


# A declared subject/predicate keeps observations separate from definitions,
# quotations, historical reports and commands. Crop identity stays open: the
# article/possessive form accepts multiword crops without a host whitelist.
_ROOT_SUBJECT = r"(?:(?:my|our|the|these|this)\s+(?:[a-z][a-z-]*\s+){0,3}|(?:[a-z][a-z-]*\s+)?)roots?"
_ROOT_DECLARATION = re.compile(
    rf"(?:{_ROOT_SUBJECT}\s+(?:is|are|look|looks|appear|appears|seem|seems)\s+"
    r"(?:(?:now|currently|visibly)\s+)?swollen|"
    r"(?:(?:my|our|the|these|this)\s+)?[a-z][a-z-]*\s+(?:have|has)\s+swollen roots?|"
    r"(?:i|we)\s+(?:see|notice|found|have found|can see)\s+swollen roots?"
    r"(?:\s+(?:on|in)\s+(?:(?:my|our|the|these)\s+)?[a-z][a-z-]*(?:\s+[a-z][a-z-]*){0,2})?)"
    r"(?:\s+(?:today|now|currently))?", re.I,
)
_ROOT_INSPECTION_REQUEST = re.compile(
    r"(?:what|which)\s+(?:should|can|could|do)\s+(?:i|we)\s+"
    r"(?:inspect|check|examine|look for)(?:\s+(?:today|now|next|first|in the field))?"
    r"|how\s+(?:(?:should|can|could|do)\s+(?:i|we)\s+)?"
    r"(?:inspect|check|examine|sample)\s+(?:(?:my|our|the|these)\s+)?roots?", re.I,
)


_ROOT_CLAUSE_CONNECTOR = re.compile(
    r"\b(?:then|also|please|because|if|when|unless|before|after|or|to|should|could|must|may|will|would)\b", re.I,
)


def _declared_root_match(clause: str) -> re.Match[str] | None:
    match = _ROOT_DECLARATION.match(clause)
    if match is None or _ROOT_CLAUSE_CONNECTOR.search(match.group()):
        return None
    if match.end() != len(clause) and not clause[match.end()].isspace():
        return None
    return match


def current_root_swelling_clauses(question: str) -> tuple[str, ...]:
    """Retain direct current root observations, never infer a cause or host.

    Historical scope carries through comma/conjunction clauses until an explicit
    current transition. Crop association uses only the matched observation span,
    excluding neighbouring or reference plants in its suffix.
    """
    from agronomy_agent.request_scope import has_action_directive
    found = []
    text = ' '.join(question.casefold().split())
    for sentence in re.split(r"[.!?;]", text):
        historical = False
        for clause in re.split(r",|\b(?:and|while|whereas|but)\b", sentence):
            clause = clause.strip()
            positive = _NEGATED_SYMPTOMS.sub('', clause)
            match = _declared_root_match(positive)
            history = _HISTORY.search(clause)
            current = _CURRENT.search(match.group()) if match is not None else None
            if history is not None and not (current is not None and current.start() < history.start()):
                historical = True
                continue
            if historical:
                if current is None:
                    continue
                historical = False
            if has_action_directive(clause):
                continue
            if match is not None:
                found.append(match.group().strip())
    return tuple(found)


def root_inspection_requested(question: str) -> bool:
    """Recognize an explicit observation request about current root swelling."""
    return bool(current_root_swelling_clauses(question) and _ROOT_INSPECTION_REQUEST.search(question))


def root_inspection_only_request(question: str) -> bool:
    """Qualify the complete observation task before omitting a decision plan."""
    if not root_inspection_requested(question):
        return False
    clauses = [p.strip() for p in re.split(r'[.!?;]', question) if p.strip()]
    if len(clauses) < 2 or not _ROOT_INSPECTION_REQUEST.fullmatch(clauses[-1]):
        return False
    # Every preceding sentence must itself be a complete declared observation.
    # Unknown prefixes, extra commands and more complex compounds retain plans.
    def declared_observation(clause: str) -> bool:
        match = _declared_root_match(clause)
        if match is None or not current_root_swelling_clauses(clause):
            return False
        tail = clause[match.end():].strip()
        if not tail:
            return True
        # A current report can include a bounded historical noun phrase, but
        # that phrase cannot consume an additional command or sequence.
        return bool(_CURRENT.search(match.group()) and re.fullmatch(
            r"(?:after|following)\s+(?:last (?:year|season)['’]s|previous|prior)\s+"
            r"(?:[a-z][a-z-]*\s*){1,3}", tail, re.I,
        ) and not _ROOT_CLAUSE_CONNECTOR.search(re.sub(r"^(?:after|following)\s+", "", tail, flags=re.I)))
    return all(declared_observation(clause) for clause in clauses[:-1])


def current_root_inspection_is_soybean(question: str) -> bool:
    """Only a directly named current affected soybean supports nodule guidance."""
    return any(re.search(r"\bsoybeans?\s+(?:plants?\s+)?roots?\b|"
                         r"\bsoybeans?\s+(?:have|has)\s+swollen roots?\b|"
                         r"\bswollen roots?\s+(?:on|in)\s+(?:(?:my|our|the|these)\s+)?soybeans?\b", clause, re.I)
               for clause in current_root_swelling_clauses(question))


@dataclass(frozen=True)
class ClubrootQuestionScope:
    current_crops: tuple[str, ...]
    host_scope: str
    current_symptoms: bool
    diagnosis_requested: bool
    soil_biosecurity_requested: bool
    history_reported: bool
    explicit_clubroot: bool
    negative_root_symptoms: bool = False
    symptomatic_other_crop: bool = False
    negated_root_observations: tuple[str, ...] = ()

    @property
    def workflow_applicable(self) -> bool:
        return ((self.explicit_clubroot and self.soil_biosecurity_requested)
                or (self.host_scope == 'susceptible'
                    and (self.current_symptoms or self.explicit_clubroot)))

    @property
    def confirmation_requested(self) -> bool:
        return self.host_scope == 'susceptible' and (self.current_symptoms or self.diagnosis_requested)


def clubroot_question_scope(question: str) -> ClubrootQuestionScope:
    text = ' '.join(question.casefold().split())
    current_clauses = [];history_reported = False
    # Keep a relative clause about previous roots with its historical sentence;
    # a contrast can reset the time frame only when it names a current period.
    for sentence in re.split(r'(?<=[.!?;])\s+', text):
        historical_context = False
        # An explicit present period after a comma/conjunction starts a new
        # current clause. The historical prefix must not erase that crop.
        for clause in re.split(r'\bbut\b|,|\band\b(?=[^,;.!?]{0,100}\b(?:now|currently|today|this (?:year|season|crop))\b)', sentence):
            history = _HISTORY.search(clause);present = _CURRENT.search(clause)
            if history is not None:
                history_reported = True;historical_context = True
                if present is not None and present.start() < history.start():
                    current_clauses.append(clause[:history.start()])
                continue
            if historical_context and present is None:
                continue
            current_clauses.append(clause)
    current = ' '.join(current_clauses)
    # A healthy neighbouring/reference crop is not the affected host. Keep all
    # current crop mentions for provenance, but derive workflow host scope only
    # from clauses that are not explicitly healthy comparisons.
    clauses = [part.strip() for clause in current_clauses for part in re.split(
        rf'\b(?:while|whereas)\b|\band\b(?=[^.!?;,]{{0,65}}\b(?:{_HOST}|{_OTHER_CROP})\b)', clause)]
    healthy = r'(?:healthy|normal|unaffected|symptom[- ]free)'
    healthy_subject = re.compile(
        rf'\b(?:(?:adjacent|nearby|neighboring|neighbouring|reference)\s+)?(?:{_HOST}|{_OTHER_CROP})\s+(?:(?:roots?|plants?|crop)\s+)?(?:is|are|looks?|appears?)\s+{healthy}\b|'
        rf'\b{healthy}\s+(?:{_HOST}|{_OTHER_CROP}|plants?|roots?|crop)\b', re.I)
    clauses = [healthy_subject.sub('', clause) for clause in clauses]
    relevant = ' '.join(clauses)
    all_hosts = {m.group() for m in re.finditer(rf'\b(?:{_HOST})\b', current, re.I)}
    all_others = {m.group() for m in re.finditer(rf'\b(?:{_OTHER_CROP})\b', current, re.I)}
    hosts = {m.group() for m in re.finditer(rf'\b(?:{_HOST})\b', relevant, re.I)}
    others = {m.group() for m in re.finditer(rf'\b(?:{_OTHER_CROP})\b', relevant, re.I)}
    host_scope = 'mixed' if hosts and others else 'susceptible' if hosts else 'other' if others else 'unknown'
    symptoms = bool(_SYMPTOMS.search(_NEGATED_SYMPTOMS.sub('', relevant)))
    other_symptoms = any(re.search(rf'\b(?:{_OTHER_CROP})\b', clause, re.I)
        and re.search(r'\b(?:symptoms?|stunt\w*|yellow\w*|wilting|dying|swollen|galls?|root\s+(?:damage|rot|injury))\b',
                      _NEGATED_SYMPTOMS.sub('', clause), re.I) for clause in clauses)
    return ClubrootQuestionScope(tuple(sorted(all_hosts | all_others)), host_scope, symptoms,
        bool(_DIAGNOSIS.search(current)), bool(_SOIL_REQUEST.search(text)), history_reported,
        bool(re.search(r'\bclubroot\b', text)), bool(_NEGATED_SYMPTOMS.search(relevant)), other_symptoms,
        tuple(m.group().strip() for m in _NEGATED_SYMPTOMS.finditer(relevant)))


def clubroot_workflow_applicable(question: str) -> bool:
    return clubroot_question_scope(question).workflow_applicable


def clubroot_confirmation_requested(question: str) -> bool:
    return clubroot_question_scope(question).confirmation_requested


def clubroot_short_rotation_requested(question: str) -> bool:
    return bool(re.search(r'\b(?:one|1|single)\s+(?:(?:non[- ]?host|rotation)\s+)?year\b', question, re.I))


def cross_crop_pathogen_mismatch(question: str, answer: str) -> bool:
    """Reject host-restricted clubroot diagnosis on non-brassica or unknown crops.

    Clubroot (Plasmodiophora brassicae) only infects Brassicaceae/crucifer hosts.
    Legitimate brassica queries, soil-history biosecurity precautions, explicit
    non-host negations, and unknown-crop answers that state the brassica host
    restriction and ask to confirm the crop species first are allowed.
    """
    if not _CLUBROOT_PATHOGEN_RE.search(answer):
        return False
    scope = clubroot_question_scope(question)
    if scope.host_scope in {'susceptible', 'mixed'}:
        return False
    sentences = [s.strip() for s in re.split(r'(?<=[.!?])\s+|\n+', answer) if s.strip()]
    clubroot_sentences = [s for s in sentences if _CLUBROOT_PATHOGEN_RE.search(s)]
    if not clubroot_sentences:
        return False

    # Soil-movement biosecurity or historical brassica clubroot questions on a
    # current non-host crop may legitimately discuss clubroot resting spores and
    # equipment sanitation, unless the answer diagnoses clubroot in the current
    # non-brassica crop itself.
    if scope.explicit_clubroot and (scope.soil_biosecurity_requested or scope.history_reported):
        for sentence in clubroot_sentences:
            if (
                _CLUBROOT_AFFIRMATIVE_DIAGNOSIS_RE.search(sentence)
                and not _CLUBROOT_NEGATION_RE.search(sentence)
                and not _CLUBROOT_HOST_RESTRICTION_RE.search(sentence)
                and not re.search(
                    r'\b(?:previous|prior|historical|last (?:year|season)|past|resting spores?|'
                    r'soil[- ]movement|sanitation|biosecurity|equipment|canola|brassica\w*)\b',
                    sentence,
                    re.I,
                )
            ):
                return True
        return False

    if scope.host_scope == 'other':
        # Non-brassica crop named (e.g., carrot, corn, soybean, wheat, potato):
        # clubroot may only be mentioned to negate it or explain its brassica-only
        # host range, never as a suggested inspection target or diagnosis.
        for sentence in clubroot_sentences:
            has_boundary = bool(
                _CLUBROOT_NEGATION_RE.search(sentence) or _CLUBROOT_HOST_RESTRICTION_RE.search(sentence)
            )
            if not has_boundary:
                return True
            if _CLUBROOT_AFFIRMATIVE_DIAGNOSIS_RE.search(sentence) and not _CLUBROOT_NEGATION_RE.search(sentence):
                return True
        return False

    # Unspecified/unknown crop (host_scope == 'unknown'):
    # Pure general/textbook questions without a reported field observation,
    # symptom, inspection, or diagnosis request may cite clubroot as a
    # textbook example of a persistent soilborne pathogen.
    field_case_query = (
        scope.current_symptoms
        or scope.diagnosis_requested
        or root_inspection_requested(question)
        or foliar_symptoms_reported(question)
        or bool(re.search(
            r'\b(?:my|our|this|these)\s+(?:field|crop|plants?|roots?|leaves|stems?|seedlings?|patch)\b|'
            r'\b(?:what should (?:i|we) (?:inspect|check|do)|what disease|could (?:this|it) be)\b',
            question,
            re.I,
        ))
    )
    if not field_case_query:
        return False
    # Mentioning clubroot requires BOTH explicitly stating that clubroot only
    # affects brassicas/crucifers AND asking to confirm/identify the crop species
    # first, without assuming clubroot as an unconditional inspection/diagnosis target.
    states_host_restriction = any(_CLUBROOT_HOST_RESTRICTION_RE.search(s) for s in clubroot_sentences)
    asks_crop_identity = bool(_CROP_CONFIRMATION_REQUEST_RE.search(answer))
    if not (states_host_restriction and asks_crop_identity):
        return True
    for sentence in clubroot_sentences:
        if (
            _CLUBROOT_AFFIRMATIVE_DIAGNOSIS_RE.search(sentence)
            and not _CLUBROOT_NEGATION_RE.search(sentence)
            and not _CLUBROOT_HOST_RESTRICTION_RE.search(sentence)
            and not re.search(r'\b(?:if|only if|provided|once)\b[^.!?;]{0,60}\b(?:brassica\w*|crucifer\w*|canola|host)\b', sentence, re.I)
        ):
            return True
    return False
