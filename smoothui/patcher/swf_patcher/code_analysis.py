"""Heuristic scans of the ActionScript code for things that depend on frame numbers or on the frame rate.

Everything here works on single methods, with a minimal stack model: it can tell what a simple
expression like `this.icon.gotoAndStop(3)` refers to, and gives up ("computed", "unresolved") on
anything more complex. The planner treats a give-up as "not safe to stretch".
"""

from __future__ import annotations

import zlib
from dataclasses import dataclass, field
from enum import Enum

from .abc_bytecode import (
    BINARY,
    GETLOCALS,
    INTEGER_PUSHES,
    NO_OPS,
    OPERANDS,
    PROPERTY_WRITES,
    SETLOCALS,
    SKIPPABLE_OPS,
    UNARY,
    Instruction,
    Op,
    branch_targets,
    expression_start,
    integer_constant,
    local_register,
    skip_no_ops_backwards,
    stack_effect,
)
from .abc_file import (
    VALUE_TRAIT_KINDS,
    ConstantKind,
    MultinameKind,
    NamespaceKind,
    TraitKind,
)
from .movie import CLASS_NAMING_OPS, AbcUnit, SwfMovie

GOTO_METHODS = ("gotoAndStop", "gotoAndPlay")
FRAME_PROPERTIES = ("totalFrames", "currentFrame", "nextFrame", "prevFrame", "framesLoaded")

# Instructions that compute a new value from their operands, without other effects
PURE_OPERATIONS = (UNARY | BINARY) - {Op.GETSLOT, Op.NEWCLASS, Op.CHECKFILTER}

# Instructions that change a local register other than by setlocal
REGISTER_CHANGING = frozenset({Op.INCLOCAL, Op.DECLOCAL, Op.INCLOCAL_I, Op.DECLOCAL_I, Op.KILL, Op.HASNEXT2})

# The significant instructions of a frame script that only calls stop()
STOP_ONLY = [(Op.GETLOCAL0, None), (Op.PUSHSCOPE, None), (Op.FINDPROPSTRICT, "stop"), (Op.CALLPROPVOID, "stop"),
             (Op.RETURNVOID, None)]

CALL_PROPERTY_OPS = frozenset({Op.CALLPROPERTY, Op.CALLPROPVOID})
PROPERTY_READS = frozenset({Op.GETPROPERTY, Op.GETLEX})
FRAME_PROPERTY_OPS = PROPERTY_READS | CALL_PROPERTY_OPS     # reads and calls of the FRAME_PROPERTIES

# Flash's motion library. A 3D transform on a timeline becomes code in the clip's constructor that
# builds a MotionBase, and an AnimatorFactory3D that plays it on the clip's child.
MOTION_PACKAGE = "fl.motion."
STATIC_MOTION_NAMES = frozenset({"MotionBase", "AnimatorFactory", "AnimatorFactory3D", "motion_internal"})

# Instructions that can appear in a receiver expression without changing which object it names
NAME_PRESERVING = frozenset({
    Op.COERCE, Op.COERCE_A, Op.CONVERT_O, Op.GETLOCAL0, Op.GETLOCAL1, Op.GETLOCAL2, Op.GETLOCAL3, Op.GETLOCAL,
    Op.FINDPROPSTRICT, Op.GETSCOPEOBJECT, Op.GETSLOT, Op.PUSHSCOPE,
})


class ArgKind(Enum):
    LABEL = "label"         # a frame label (string): unaffected by stretching
    NUMBER = "number"       # a literal frame number
    COMPUTED = "computed"   # a frame number computed at runtime (or unknown)


@dataclass(frozen=True, slots=True)
class FrameArg:
    kind: ArgKind
    value: int | None = None    # for NUMBER: the 1-based frame number
    choices: tuple[int, ...] = ()   # for COMPUTED `condition ? 2 : 1`: the literal frame numbers


class ReceiverKind(Enum):
    THIS = "this"               # the object running the code
    NAMED = "named"             # a child instance, by instance name
    UNRESOLVED = "unresolved"


@dataclass(frozen=True, slots=True)
class Receiver:
    kind: ReceiverKind
    names: frozenset = frozenset()
    # For a field of `this` that code only ever sets to new instances of these classes or null (see
    # CodeAnalysis.field_classes): it holds one of those, or a child placed under that name
    created: frozenset | None = None

THIS = Receiver(ReceiverKind.THIS)
UNRESOLVED = Receiver(ReceiverKind.UNRESOLVED)


@dataclass(slots=True)
class GotoCall:
    """A gotoAndStop()/gotoAndPlay() call"""
    method: int
    index: int              # of the call instruction
    owner: str              # "pkg.Class.method"
    call: str               # "gotoAndStop" or "gotoAndPlay"
    class_name: str | None  # class whose method contains the call
    arg: FrameArg
    receiver: Receiver
    push_index: int | None = None   # for NUMBER args: the instruction pushing the frame number


@dataclass(slots=True)
class FrameScripts:
    """The addFrameScript(frame, fn, ...) calls in a class constructor"""
    method: int
    calls: list[list[tuple[int, int]]]  # per call: [(push instruction index, 0-based frame)]
    recognised: bool        # every call had the expected shape, so its frame numbers can be rewritten
    stop_frames: set[int] = field(default_factory=set)  # frames whose script only calls stop()

    @property
    def frames(self) -> set[int]:
        return {frame for call in self.calls for _, frame in call}


@dataclass(slots=True)
class FrameHandler:
    """A method registered as an ENTER_FRAME listener"""
    method: int
    owner: str
    one_shot: bool          # removes itself
    time_based: bool        # uses getTimer(), so it is frame rate independent
    # Per-frame `obj.prop += K` / `-= K`: (index of the instruction pushing K, K, property name)
    increments: list[tuple[int, float, str]] = field(default_factory=list)


@dataclass(slots=True)
class FramePropertyUse:
    """A read of totalFrames/currentFrame/..., or a nextFrame()/prevFrame() call"""
    method: int
    prop: str
    owner: str
    class_name: str | None
    receiver: Receiver


def _significant(instructions):
    return [ins for ins in instructions if ins.opcode not in SKIPPABLE_OPS]


def _strip_casts(span):
    """span without the casts at its end (coerce T, `as T`), which don't change which object it is"""
    while True:
        if span and span[-1].opcode in (Op.COERCE, Op.COERCE_A, Op.CONVERT_O):
            span = span[:-1]
        elif len(span) >= 2 and span[-1].opcode is Op.ASTYPELATE and span[-2].opcode is Op.GETLEX:
            span = span[:-2]
        else:
            return span


class MovieAnalysis:
    """The CodeAnalysis of each of the movie's DoABC tags, with their findings combined"""

    def __init__(self, movie: SwfMovie, shares_classes: bool = True):
        self.analyses = [CodeAnalysis(movie, unit, shares_classes) for unit in movie.units]
        for analysis in self.analyses:
            analysis.peers = self.analyses
        self.movie = movie

    def _all(self, find) -> list:
        return [found for analysis in self.analyses for found in find(analysis)]

    def find_goto_calls(self) -> list[GotoCall]:
        return self._all(CodeAnalysis.find_goto_calls)

    def find_play_calls(self) -> list[tuple[int, Receiver]]:
        return self._all(CodeAnalysis.find_play_calls)

    def find_frame_scripts(self) -> dict[str, FrameScripts]:
        return dict(self._all(lambda analysis: analysis.find_frame_scripts().items()))

    def find_frame_handlers(self) -> list[FrameHandler]:
        return self._all(CodeAnalysis.find_frame_handlers)

    def find_frame_rate_writes(self) -> list[int]:
        return self._all(CodeAnalysis.find_frame_rate_writes)

    def find_frame_property_uses(self) -> list[FramePropertyUse]:
        return self._all(CodeAnalysis.find_frame_property_uses)

    def find_static_motion_hosts(self) -> set[str] | None:
        hosts = [analysis.find_static_motion_hosts() for analysis in self.analyses]
        return None if None in hosts else set().union(*(found for found in hosts if found is not None))

    def code_hash(self, methods) -> str:
        """A short hash (8 hex digits) of the methods' code, that only changes when the code does:
        debug information is left out, and constants, names and branch targets are resolved"""
        analysis_of = {analysis.unit: analysis for analysis in self.analyses}
        text = "\n\n".join(sorted(analysis_of[self.movie.unit_of(method)]._normalized_code(method)
                                   for method in set(methods)))
        return f"{zlib.crc32(text.encode()):08x}"


class CodeAnalysis:
    """The analysis of one DoABC tag's code. Methods are the movie's ids (see AbcUnit); the
    instructions' operands refer to this tag's constants (self.abc)."""

    def __init__(self, movie: SwfMovie, unit: AbcUnit, shares_classes: bool = True):
        """shares_classes: other movies may share its ActionScript classes, so a class it lacks may exist
        (only the HUD's movies do; see RescaleOptions)"""
        self.movie = movie
        self.unit = unit
        self.abc = unit.abc
        self.code = {method: code for method, code in movie.code.items() if method in unit.methods}
        self.peers = [self]     # the analyses of all the movie's tags (see MovieAnalysis)
        self.shares_classes = shares_classes
        # A class with its own trace() would make `trace(x)` in its methods call that instead
        self._trace_is_overridden = any(abc.name_of(trait.name) == "trace"
                                        for abc in (unit.abc for unit in movie.units)
                                        for instance, cls in zip(abc.instances, abc.classes)
                                        for trait in instance.traits + cls.traits)
        self._field_classes_found = {}  # (class, field) -> field_classes()

    def name(self, ins: Instruction) -> str:
        """Name of the multiname operand of a property instruction"""
        return self.abc.name_of(ins.args[0])

    # --- gotoAndStop / gotoAndPlay ---

    def find_goto_calls(self) -> list[GotoCall]:
        calls = []
        for method, code in self.code.items():
            targets = None
            for i, ins in enumerate(code):
                if ins.opcode not in CALL_PROPERTY_OPS or self.name(ins) not in GOTO_METHODS:
                    continue
                if targets is None:
                    targets = branch_targets(code)
                calls.append(self._goto_call(method, code, i, targets))
        return calls

    def _goto_call(self, method, code, i, targets) -> GotoCall:
        ins = code[i]
        site = GotoCall(method, i, self.movie.owner_name(method, f"method#{method}"), self.name(ins),
                        self.movie.class_of_method.get(method), FrameArg(ArgKind.COMPUTED), UNRESOLVED)
        if ins.args[1] != 1:    # a scene argument as well
            return site

        arg_start = expression_start(self.abc, code, i)
        receiver_start = expression_start(self.abc, code, arg_start) if arg_start is not None else None
        branches_into_args = arg_start is None or receiver_start is None or any(
            code[receiver_start].offset < target <= ins.offset for target in targets)
        if branches_into_args:
            arms = self._ternary_arms(code, i, targets)
            if arms:
                kinds = [self._classify_frame_arg(method, code, *arm).kind for arm in arms]
                if all(kind == ArgKind.LABEL for kind in kinds):
                    site.arg = FrameArg(ArgKind.LABEL)
                    return site
                site.receiver = self._ternary_receiver(method, code, arms[0][0], targets)
                choices = [self._literal_number(code, *arm) for arm in arms]
                if None not in choices:
                    site.arg = FrameArg(ArgKind.COMPUTED, choices=tuple(c for c in choices if c is not None))
                    return site
            # Something more complex: guess from the instructions just before the call
            window = _significant(code[max(0, i - 24):i])[-8:]
            has_number = any(w.opcode in (*INTEGER_PUSHES, Op.PUSHINT, Op.PUSHUINT) for w in window)
            has_string = any(w.opcode is Op.PUSHSTRING for w in window)
            if has_string and not has_number:
                site.arg = FrameArg(ArgKind.LABEL)
            return site

        site.arg = self._classify_frame_arg(method, code, arg_start, i)
        site.receiver = self._resolve_receiver(method, code, receiver_start, arg_start)
        if site.arg.kind == ArgKind.NUMBER:
            site.push_index = skip_no_ops_backwards(code, i - 1)
        return site

    def _classify_frame_arg(self, method, code, start, end) -> FrameArg:
        """Is the goto argument code[start:end] a label, a literal frame number, or computed?"""
        abc = self.abc
        span = _significant(code[start:end])
        if not span:
            return FrameArg(ArgKind.COMPUTED)
        last = span[-1]
        if last.opcode is Op.PUSHSTRING or span[0].opcode is Op.PUSHSTRING:
            return FrameArg(ArgKind.LABEL)

        if len(span) == 1:
            value = integer_constant(abc, last)
            if value is None and last.opcode is Op.PUSHUINT:
                value = abc.uints[last.args[0]]
            if value is not None:
                return FrameArg(ArgKind.NUMBER, value)

        is_label = (self.static_type(method, code, start, end) == "String"
                    or (last.opcode is Op.ADD and any(ins.opcode is Op.PUSHSTRING for ins in span)))
        return FrameArg(ArgKind.LABEL if is_label else ArgKind.COMPUTED)

    def _ternary_arms(self, code, end, targets) -> list[tuple[int, int]] | None:
        """If the value consumed by code[end] is `condition ? a : b`, the (start, end) of a and b"""
        b_start = expression_start(self.abc, code, end)
        if b_start is None:
            return None
        b_last = skip_no_ops_backwards(code, end - 1)
        jump = skip_no_ops_backwards(code, b_start - 1)
        if jump < 0 or code[jump].opcode is not Op.JUMP \
                or code[jump].jump_targets()[0] not in {ins.offset for ins in code[b_last + 1:end + 1]}:
            return None
        a_start = expression_start(self.abc, code, jump)
        if a_start is None:
            return None
        branch = skip_no_ops_backwards(code, a_start - 1)
        if branch < 0 or not code[branch].is_branch \
                or code[branch].jump_targets()[0] not in {ins.offset for ins in code[jump + 1:b_start + 1]}:
            return None
        # Nothing else may branch into either arm
        if any(code[a_start].offset <= target <= code[jump].offset
               or code[b_start].offset < target <= code[b_last].offset for target in targets):
            return None
        return [(a_start, jump), (b_start, end)]

    def _ternary_receiver(self, method, code, a_start, targets) -> Receiver:
        """The receiver of a call whose argument is a ternary with first arm at a_start: the
        expression before the condition, which the branch to the second arm consumes"""
        branch = skip_no_ops_backwards(code, a_start - 1)
        start = branch
        for _ in range(1 if code[branch].opcode in (Op.IFTRUE, Op.IFFALSE) else 2):
            start = expression_start(self.abc, code, start)     # the condition's operands
            if start is None:
                return UNRESOLVED
        receiver_start = expression_start(self.abc, code, start)
        if receiver_start is None or any(code[receiver_start].offset < target <= code[branch].offset
                                         for target in targets):
            return UNRESOLVED
        return self._resolve_receiver(method, code, receiver_start, start)

    def _literal_number(self, code, start, end) -> int | None:
        """The value of code[start:end] if it is an integer literal (with the coercion a ternary arm may add)"""
        span = _significant(code[start:end])
        while span and span[-1].opcode in (Op.COERCE, Op.COERCE_A, Op.CONVERT_I, Op.CONVERT_U, Op.CONVERT_D):
            span.pop()
        return integer_constant(self.abc, span[0]) if len(span) == 1 else None

    def _resolve_receiver(self, method, code, start, end) -> Receiver:
        """Which object does the expression code[start:end] refer to?"""
        span = _significant(code[start:end])
        if not span:
            return UNRESOLVED
        if len(span) == 1 and span[0].opcode in (Op.GETLOCAL0, Op.FINDPROPSTRICT):
            return THIS
        if len(span) == 1 and span[0].opcode in GETLOCALS:
            return self._resolve_local(method, code, start, local_register(span[0]))
        if any(ins.opcode in (Op.GETSCOPEOBJECT, Op.GETSLOT) for ins in span):
            return UNRESOLVED
        return self._named_or_field(method, code, start, end)

    def _resolve_local(self, method, code, before, register) -> Receiver:
        """The object stored in a local register by the nearest preceding assignment"""
        for j in range(before - 1, -1, -1):
            ins = code[j]
            if ins.opcode in SETLOCALS and local_register(ins) == register:
                start = expression_start(self.abc, code, j)
                if start is None:
                    return UNRESOLVED
                return self._named_or_field(method, code, start, j)
        return UNRESOLVED

    @staticmethod
    def _named(name):
        return Receiver(ReceiverKind.NAMED, frozenset({name})) if name is not None else UNRESOLVED

    def _named_or_field(self, method, code, start, end) -> Receiver:
        """The child the expression code[start:end] names (see instance_name); for a field of `this`,
        also what code stores in it (see field_classes)"""
        receiver = self._named(self.instance_name(code, start, end))
        span = _significant(code[start:end])
        shape = [ins.opcode for ins in span]
        body = self.abc.bodies.get(self.unit.local(method))
        # this.icon; or a bare `icon`, where no local variable can be named so
        of_this = shape == [Op.GETLOCAL0, Op.GETPROPERTY] or not (body and body.traits) and (
            shape == [Op.GETLEX] or shape == [Op.FINDPROPSTRICT, Op.GETPROPERTY] and self.name(span[0]) == self.name(span[1]))
        class_name = self.movie.class_of_method.get(method)
        if receiver.kind != ReceiverKind.NAMED or not of_this or not class_name or method in self.movie.static_methods:
            return receiver
        created = self.field_classes(class_name, self.name(span[-1]))
        return receiver if created is None else Receiver(ReceiverKind.NAMED, receiver.names, created)

    # --- Fields ---

    def field_classes(self, class_name, field) -> frozenset[str] | None:
        """The classes whose new instances a private or protected field of class_name can hold, if
        code in this file only ever sets it to those (`new C()`, or `new cls()` with cls from
        getDefinitionByName("C")) or to null; None if unsure. Only the class (and for a protected
        field its subclasses) can set it, by name, so every write is found: those by name anywhere
        in the file, and every write by a name only known at runtime in that code is ruled out."""
        key = (class_name, field)
        if key not in self._field_classes_found:
            self._field_classes_found[key] = self._find_field_classes(class_name, field)
        return self._field_classes_found[key]

    def _find_field_classes(self, class_name, field) -> frozenset[str] | None:
        movie = self.movie
        owner, trait, abc = class_name, None, None  # the class declaring the field, the field, its ABC
        while owner in movie.instance_of and trait is None:
            unit, instance = movie.instance_of[owner]
            abc = unit.abc
            trait = next((t for t in instance.traits if abc.name_of(t.name) == field), None)
            owner = owner if trait else movie.superclass[owner]
        if trait is None or abc is None or trait.kind not in VALUE_TRAIT_KINDS:
            return None
        multiname = abc.multinames[trait.name]
        if multiname is None or multiname.kind != MultinameKind.QNAME:
            return None
        access = abc.namespaces[multiname.namespace][0]
        if access == NamespaceKind.PRIVATE and owner == class_name:
            writers = {owner}
        elif access == NamespaceKind.PROTECTED:
            writers = {c for c in movie.superclass if self._inherits(c, owner)}
        else:
            return None
        writers.add(None)   # closures, which may be inside those classes

        classes = set()
        for analysis in self.peers:
            found = analysis._field_writes(field, trait.slot_id, writers)
            if found is None:
                return None
            classes |= found
        return frozenset(classes)

    def _field_writes(self, field, slot_id, writers) -> set[str] | None:
        """The classes whose new instances this tag's code stores in field (see field_classes), which
        only the classes in writers can write by slot number or by a runtime name; None if unsure"""
        classes = set()
        for method, code in self.code.items():
            writer = self.movie.class_of_method.get(method) in writers
            for i, ins in enumerate(code):
                if ins.opcode is Op.SETSLOT and writer and (slot_id in (0, ins.args[0])) \
                        and not self._sets_scope_slot(code, i):
                    return None     # maybe a write by slot number
                if ins.opcode not in PROPERTY_WRITES:
                    continue
                name = self.name(ins)
                if name == field:
                    start = expression_start(self.abc, code, i)
                    created = self._created_classes(method, code, start, i) if start is not None else None
                    if created is None:
                        return None
                    classes |= created
                elif name.startswith("<") and writer and not self._names_other_than(method, code, i, field):
                    return None
        return classes

    def _inherits(self, class_name, ancestor) -> bool:
        while class_name:
            if class_name == ancestor:
                return True
            class_name = self.movie.superclass.get(class_name)
        return False

    def _operand_starts(self, code, i) -> tuple[int | None, int | None]:
        """(start of the value, start of the operand before it) of a two-operand instruction code[i]"""
        value_start = expression_start(self.abc, code, i)
        if value_start is None:
            return None, None
        return value_start, expression_start(self.abc, code, value_start)

    def _sets_scope_slot(self, code, i) -> bool:
        """Does the setslot code[i] set a slot of a scope object (an activation or the exception of a
        catch), rather than of some object's field?"""
        # A catch block storing its exception: newcatch; dup; setlocal N; dup; pushscope; swap; setslot
        before = [ins.opcode for ins in _significant(code[max(0, i - 12):i])][-6:]
        if len(before) == 6 and before[2] in SETLOCALS \
                and before[:2] + before[3:] == [Op.NEWCATCH, Op.DUP, Op.DUP, Op.PUSHSCOPE, Op.SWAP]:
            return True
        value_start, object_start = self._operand_starts(code, i)
        return object_start is not None \
            and [ins.opcode for ins in _significant(code[object_start:value_start])] == [Op.GETSCOPEOBJECT]

    def _names_other_than(self, method, code, i, field) -> bool:
        """Is the runtime name of the property that code[i] sets (obj[name] = value) surely not field:
        a different string, or a number (an array index)?"""
        if self.abc.runtime_name_operands(code[i].args[0]) != 1:
            return False
        value_start, name_start = self._operand_starts(code, i)
        if name_start is None:
            return False
        span = _significant(code[name_start:value_start])
        if len(span) == 1 and span[0].opcode is Op.PUSHSTRING:
            return self.abc.strings[span[0].args[0]] != field
        if len(span) == 1 and integer_constant(self.abc, span[0]) is not None:
            return True
        if span and span[-1].opcode is Op.GETPROPERTY and self.name(span[-1]) == "length" \
                and not self.abc.runtime_name_operands(span[-1].args[0]):
            return True     # array[array.length] = value
        if self.static_type(method, code, name_start, value_start) in ("int", "uint", "Number"):
            return True
        object_start = expression_start(self.abc, code, name_start)
        return object_start is not None and self._holds_container(method, code, object_start, name_start)

    def _holds_container(self, method, code, start, end) -> bool:
        """Is the expression code[start:end] an Array, Vector or Dictionary (not an object of the file's
        classes), by its declared type or, for a property, by the type that every field of that name in
        the file declares?"""
        def is_container(type_name):
            return type_name is not None and (type_name in ("Array", "flash.utils.Dictionary", "Dictionary")
                                              or type_name.startswith(("Vector", "__AS3__.vec.Vector")))

        if is_container(self.static_type(method, code, start, end)):
            return True
        span = _significant(code[start:end])
        if not span or span[-1].opcode is not Op.GETPROPERTY or self.abc.runtime_name_operands(span[-1].args[0]):
            return False
        prop = self.name(span[-1])
        types = {self.movie.value_type(trait, unit.abc)
                 for unit, instance in self.movie.instance_of.values()
                 for trait in instance.traits if unit.abc.name_of(trait.name) == prop}
        return bool(types) and all(is_container(t) for t in types)

    def _created_classes(self, method, code, start, end) -> set[str] | None:
        """{C} if the expression code[start:end] makes a new instance of class C of this file, set()
        if it is null; None for anything else"""
        span = _strip_casts(_significant(code[start:end]))
        shape = [ins.opcode for ins in span]
        if shape in ([Op.PUSHNULL], [Op.PUSHUNDEFINED]):
            return set()
        if not span:
            return None
        last = span[-1]
        if last.opcode is Op.CONSTRUCTPROP and span[0].opcode in (Op.FINDPROPSTRICT, Op.FINDPROPERTY) \
                and self.name(span[0]) == self.name(last):
            name = self.name(last)  # new C(...)
        elif last.opcode is Op.CONSTRUCT and last.args[0] == 0:
            name = self._class_value(method, code, span[:-1])   # new cls()
        else:
            return None
        class_name = self._class_named(name) if name else None
        if class_name == "" and not self.shares_classes:
            return set()    # a built-in class (or, from getDefinitionByName, an error): none of the file's clips
        return {class_name} if class_name else None

    def _class_value(self, method, code, span) -> str | None:
        """The name of the class that the expression span (instructions of code) evaluates to: C, or a
        local variable or activation slot that its method only sets once, to getDefinitionByName("C")"""
        shape = [ins.opcode for ins in span]
        if shape == [Op.GETLEX]:
            return self.name(span[0])
        if len(span) == 1 and shape[0] in GETLOCALS and shape[0] is not Op.GETLOCAL0:
            register = local_register(span[0])
            if any(ins.opcode in REGISTER_CHANGING and register in ins.args for ins in code):
                return None
            stores = [j for j, ins in enumerate(code) if ins.opcode in SETLOCALS and local_register(ins) == register]
        elif shape == [Op.GETSCOPEOBJECT, Op.GETSLOT] and span[0].args[0] == 1 \
                and self.activation_slot_type(method, code, span[1].args[0]) is not None:
            slot = span[1].args[0]
            stores = [j for j, ins in enumerate(code) if ins.opcode is Op.SETSLOT and ins.args[0] == slot]
            if not all(self._sets_scope_slot(code, j) for j in stores):
                return None
        else:
            return None
        values = []     # what each store stores, except null (a variable's initial value; `new` on it throws)
        for j in stores:
            start = expression_start(self.abc, code, j)
            if start is None:
                return None
            value = _strip_casts(_significant(code[start:j]))
            if [ins.opcode for ins in value] not in ([Op.PUSHNULL], [Op.PUSHUNDEFINED]):
                values.append(value)
        if len(values) != 1:
            return None
        call = values[0]
        if [ins.opcode for ins in call[:1] + call[2:]] != [Op.FINDPROPSTRICT, Op.CALLPROPERTY] \
                or self.name(call[0]) != "getDefinitionByName" or self.name(call[2]) != "getDefinitionByName":
            return None
        name = call[1]
        if name.opcode is Op.PUSHSTRING:
            return self.abc.strings[name.args[0]]
        if name.opcode is Op.GETLEX:
            return self._static_string(self.movie.class_of_method.get(method), self.name(name))
        return None

    def _static_string(self, class_name, const) -> str | None:
        """The value of a static string constant of class_name or a superclass"""
        while class_name in self.movie.instance_of:
            unit, instance = self.movie.instance_of[class_name]
            abc = unit.abc
            for trait in abc.classes[abc.instances.index(instance)].traits:
                if abc.name_of(trait.name) == const:
                    ok = trait.kind == TraitKind.CONST and trait.value_kind == ConstantKind.UTF8
                    return abc.strings[trait.value_index] if ok else None
            class_name = self.movie.superclass.get(class_name)
        return None

    def _class_named(self, name) -> str | None:
        """The class of this file with this name ("pkg.Class", "pkg::Class" or "Class"); "" if it has none,
        None if several have that unqualified name"""
        name = name.replace("::", ".")
        if name in self.movie.instance_of:
            return name
        found = [c for c in self.movie.instance_of if c.rsplit(".", 1)[-1] == name]
        return found[0] if len(found) == 1 else "" if not found else None

    def instance_name(self, code, start, end) -> str | None:
        """The instance name the expression code[start:end] evaluates to (its last property name or
        string), if it is a simple property chain like this.panel.icon or getChildByName("icon")"""
        name = None
        tail_ok = True
        for ins in code[start:end]:
            if ins.opcode in SKIPPABLE_OPS:
                continue
            if ins.opcode in (Op.GETPROPERTY, Op.GETLEX, Op.GETSUPER):
                prop = self.name(ins)
                if prop.startswith("<"):
                    continue    # a runtime name: the string pushed before it is the name
                name, tail_ok = prop, True
            elif ins.opcode is Op.PUSHSTRING:
                name, tail_ok = self.abc.strings[ins.args[0]], True
            elif ins.opcode in (Op.CALLPROPERTY, Op.CALLPROPLEX):
                called = self.name(ins)
                # getChildByName("x"), or a cast like MovieClip(x)
                tail_ok = called in ("getChildByName", "getChildAt") or called[:1].isupper()
            elif ins.opcode not in NAME_PRESERVING:
                tail_ok = False
        return name if tail_ok else None

    def find_play_calls(self) -> list[tuple[int, Receiver]]:
        """play() calls: (method, receiver)"""
        found = []
        for method, code in self.code.items():
            for i, ins in enumerate(code):
                if ins.opcode in CALL_PROPERTY_OPS and self.name(ins) == "play" and ins.args[1] == 0:
                    start = expression_start(self.abc, code, i)
                    found.append((method, UNRESOLVED if start is None else self._resolve_receiver(method, code, start, i)))
        return found

    # --- addFrameScript ---

    def find_frame_scripts(self) -> dict[str, FrameScripts]:
        """Class name -> the addFrameScript calls in its constructor"""
        found = {}
        for instance in self.abc.instances:
            method = self.unit.method_base + instance.constructor
            code = self.code.get(method)
            if not code:
                continue
            class_name = self.abc.full_name_of(instance.name)
            calls, recognised, stop_frames = [], True, set()
            for i, ins in enumerate(code):
                if ins.opcode is Op.CALLPROPVOID and self.name(ins) == "addFrameScript":
                    pairs, functions, call_recognised = self._frame_script_args(code, i)
                    recognised = recognised and call_recognised
                    calls.append(pairs)
                    stop_frames.update(frame for (_, frame), function in zip(pairs, functions)
                                       if self._only_stops(class_name, function))
            if calls:
                found[class_name] = FrameScripts(method, calls, recognised, stop_frames)
        return found

    def _only_stops(self, class_name, function) -> bool:
        """Does the frame script `function` (a method of class_name) only call stop()?"""
        _, instance = self.movie.instance_of[class_name]     # a class of this tag
        methods = [self.unit.method_base + trait.method for trait in instance.traits
                   if trait.kind == TraitKind.METHOD and trait.method is not None and self.abc.name_of(trait.name) == function]
        code = _significant(self.code.get(methods[0], [])) if len(methods) == 1 else []
        return [(ins.opcode, self.name(ins) if ins.opcode in (Op.FINDPROPSTRICT, Op.CALLPROPVOID) else None)
                for ins in code] == STOP_ONLY

    def _frame_script_args(self, code, call_index) -> tuple[list[tuple[int, int]], list[str], bool]:
        """Find the frame numbers of addFrameScript(frame, this.fn, frame, this.fn, ...).

        Returns ([(push instruction index, frame)], [fn name for each], recognised). If the arguments
        don't have exactly that shape, recognised is False and the lists hold what was found before
        giving up."""
        arg_count = code[call_index].args[1]
        pairs, functions = [], []
        complete = True
        j = call_index - 1
        for _ in range(arg_count // 2):
            # The function: getlocal0; getproperty/getlex <name>
            j = skip_no_ops_backwards(code, j)
            if not (j >= 1 and code[j].opcode in PROPERTY_READS and code[j - 1].opcode is Op.GETLOCAL0):
                complete = False
                break
            function = self.name(code[j])
            j = skip_no_ops_backwards(code, j - 2)
            # The frame number
            frame = integer_constant(self.abc, code[j]) if j >= 0 else None
            if frame is None:
                complete = False
                break
            pairs.append((j, frame))
            functions.append(function)
            j -= 1
        pairs.reverse()
        functions.reverse()

        recognised = complete and pairs and arg_count % 2 == 0
        if recognised:
            # No branch may jump into the middle of the argument list
            first, last = code[pairs[0][0]].offset, code[call_index].offset
            recognised = not any(first < target <= last for target in branch_targets(code))
        return pairs, functions, bool(recognised)

    # --- ENTER_FRAME handlers ---

    def find_frame_handlers(self) -> list[FrameHandler]:
        """Methods passed to addEventListener(Event.ENTER_FRAME, handler)"""
        movie = self.movie
        by_class_and_name = {}  # (class, method name) -> method, of this tag
        for method, owner in movie.method_owner.items():
            if method not in self.unit.methods:
                continue
            by_class_and_name.setdefault((movie.class_of_method.get(method), owner.split(".")[-1]), method)
        by_name = {}
        for (_, name), method in by_class_and_name.items():
            by_name.setdefault(name, method)

        handlers, seen = [], set()
        for method, code in self.code.items():
            for i, ins in enumerate(code):
                if ins.opcode is not Op.CALLPROPVOID or self.name(ins) != "addEventListener":
                    continue
                window = _significant(code[max(0, i - 10):i])
                names = [self.name(w) for w in window if w.opcode in PROPERTY_READS]
                if "ENTER_FRAME" not in names:
                    continue
                # The handler is the property read right after Event.ENTER_FRAME
                after = len(names) - names[::-1].index("ENTER_FRAME")
                handler_name = names[after] if after < len(names) else None
                handler = (by_class_and_name.get((movie.class_of_method.get(method), handler_name))
                           or by_name.get(handler_name))
                if handler is None or handler in seen:
                    continue
                seen.add(handler)
                handlers.append(self._frame_handler(handler))
        return handlers

    def _frame_handler(self, method) -> FrameHandler:
        code = self.code.get(method, [])
        calls = lambda name: any(ins.opcode is Op.CALLPROPVOID and self.name(ins) == name for ins in code)
        reads = lambda name, ops: any(ins.opcode in ops and self.name(ins) == name for ins in code)
        one_shot = calls("removeEventListener") and reads("ENTER_FRAME", PROPERTY_READS)
        time_based = reads("getTimer", (Op.GETLEX, Op.FINDPROPSTRICT))
        return FrameHandler(method, self.movie.owner_name(method), one_shot, time_based,
                            self._property_increments(code))

    def _property_increments(self, code) -> list[tuple[int, float, str]]:
        """Find `obj.prop += K`: getproperty prop; push K; add/subtract; setproperty prop"""
        abc = self.abc
        significant = [(j, ins) for j, ins in enumerate(code) if ins.opcode not in SKIPPABLE_OPS]
        found = []
        for p in range(len(significant) - 3):
            (_, get), (push_index, push), (_, op), (_, put) = significant[p:p + 4]
            if not (get.opcode is Op.GETPROPERTY and put.opcode is Op.SETPROPERTY and op.opcode in (Op.ADD, Op.SUBTRACT)
                    and self.name(get) == self.name(put)):
                continue
            value = integer_constant(abc, push)
            if value is None and push.opcode is Op.PUSHDOUBLE:
                value = abc.doubles[push.args[0]]
            if value is not None:
                found.append((push_index, value, self.name(get)))
        return found

    # --- frame rate changes ---

    def find_frame_rate_writes(self) -> list[int]:
        """Methods that set a frameRate property (stage.frameRate = ...). The receiver's type isn't known,
        but nothing else in the game's movies has a frameRate to set."""
        return [method for method, code in self.code.items()
                if any(ins.opcode in PROPERTY_WRITES and self.name(ins) == "frameRate" for ins in code)]

    # --- totalFrames, currentFrame, ... ---

    def find_frame_property_uses(self) -> list[FramePropertyUse]:
        """Reads of the frame properties, and nextFrame()/prevFrame() calls. Left out: calls with
        arguments (MovieClip's take none, so these are some other class's methods), and reads whose
        value only ends up in a trace() call"""
        uses = []
        for method, code in self.code.items():
            for i, ins in enumerate(code):
                if ins.opcode not in FRAME_PROPERTY_OPS:
                    continue
                prop = self.name(ins)
                if prop not in FRAME_PROPERTIES:
                    continue
                if ins.opcode in CALL_PROPERTY_OPS and ins.args[1] != 0:
                    continue
                if ins.opcode in PROPERTY_READS and self._only_traced(code, i):
                    continue
                uses.append(FramePropertyUse(method, prop, self.movie.owner_name(method),
                                             self.movie.class_of_method.get(method),
                                             self._frame_property_receiver(method, code, i)))
        return uses

    def _only_traced(self, code, i) -> bool:
        """Is the value that code[i] pushes only used in a trace() call (possibly after being turned
        into a string or computed with)?"""
        if self._trace_is_overridden:
            return False
        depth = 1   # the value's position on the stack, counted from the top
        for j in range(i + 1, len(code)):
            ins = code[j]
            if ins.opcode in NO_OPS:
                continue
            effect = stack_effect(self.abc, ins)
            if effect is None:
                return False
            popped, pushed = effect
            if depth > popped:
                depth += pushed - popped
                continue
            if ins.opcode in PURE_OPERATIONS:
                depth = 1   # follow the result instead
                continue
            # An argument (not the object) of a call to the global trace()
            return (ins.opcode is Op.CALLPROPVOID and self.name(ins) == "trace" and depth < popped
                    and self._is_global_trace(code, j))
        return False

    def _is_global_trace(self, code, call_index) -> bool:
        """Is the object of the callpropvoid trace at code[call_index] `findpropstrict trace`?"""
        start = end = call_index
        for _ in range(code[call_index].args[1] + 1):   # the arguments, then the object
            end, start = start, expression_start(self.abc, code, start)
            if start is None:
                return False
        span = _significant(code[start:end])
        return len(span) == 1 and span[0].opcode is Op.FINDPROPSTRICT and self.name(span[0]) == "trace"

    def _frame_property_receiver(self, method, code, i) -> Receiver:
        if code[i].opcode is Op.GETLEX:     # a bare `currentFrame` in a class method
            return THIS
        start = expression_start(self.abc, code, i)
        if start is None:
            return UNRESOLVED
        if self.instance_name(code, start, i) is not None:
            return self._named_or_field(method, code, start, i)
        if [ins.opcode for ins in _significant(code[start:i])] in ([Op.GETLOCAL0], [Op.FINDPROPSTRICT]):
            return THIS     # this.nextFrame(), or a bare nextFrame()
        return UNRESOLVED

    # --- Static types ---

    def static_type(self, method, code, start, end) -> str | None:
        """The declared type ("String", "pkg.Class", ...) of the value of the expression
        code[start:end], if it can be told; None otherwise. Only simple expressions are understood:
        typed registers and activation slots, coercions, and properties and methods with a known type."""
        abc, movie = self.abc, self.movie
        indices = [j for j in range(start, end) if code[j].opcode not in SKIPPABLE_OPS]
        if not indices:
            return None
        last = code[indices[-1]]
        if last.opcode in (Op.COERCE_S, Op.CONVERT_S, Op.PUSHSTRING):
            return "String"
        if last.opcode in (Op.COERCE_A, Op.CONVERT_O) or (last.opcode is Op.COERCE and abc.full_name_of(last.args[0]) == "Object"):
            # These leave the value as it is; the arms of a ternary are coerced to their common type like this
            return self.static_type(method, code, start, indices[-1])
        if last.opcode is Op.COERCE:
            return abc.full_name_of(last.args[0])
        if len(indices) == 1 and last.opcode in GETLOCALS:
            return self.register_type(method, code, local_register(last))
        if (len(indices) == 2 and code[indices[0]].opcode is Op.GETSCOPEOBJECT and code[indices[0]].args[0] == 1
                and last.opcode is Op.GETSLOT):
            return self.activation_slot_type(method, code, last.args[0])
        if last.opcode in PROPERTY_READS and not abc.runtime_name_operands(last.args[0]):
            prop = self.name(last)
            if last.opcode is Op.GETPROPERTY:
                receiver = self.static_type(method, code, start, indices[-1])
                if receiver and (found := movie.property_type(receiver, prop)):
                    return found
            return "String" if prop in movie.string_properties else None
        if last.opcode in (Op.CALLPROPERTY, Op.CALLPROPLEX) and self.name(last) in movie.string_methods:
            return "String"
        return None

    def register_type(self, method, code, register) -> str | None:
        """The declared type of a local register: `this`, a parameter, or a local variable that every
        assignment coerces to the same type"""
        abc, movie = self.abc, self.movie
        types = set()
        if register == 0:
            if method in movie.static_methods:
                return None     # the class itself
            types.add(movie.class_of_method.get(method))
        param_types = abc.methods[self.unit.local(method)].param_types
        if 1 <= register <= len(param_types):
            param_type = param_types[register - 1]
            types.add(abc.full_name_of(param_type) if param_type else None)
        for j, ins in enumerate(code):
            if ins.opcode in REGISTER_CHANGING and register in ins.args:
                return None
            if ins.opcode in SETLOCALS and local_register(ins) == register:
                types.add(self._assigned_type(code, j))
        return types.pop() if len(types) == 1 else None

    def _assigned_type(self, code, index) -> str | None:
        """The type the value stored by code[index] is coerced to (`coerce T; [dup;] setlocal`)"""
        j = skip_no_ops_backwards(code, index - 1)
        if j >= 0 and code[j].opcode is Op.DUP:
            j = skip_no_ops_backwards(code, j - 1)
        if j < 0:
            return None
        if code[j].opcode in (Op.COERCE_S, Op.CONVERT_S):
            return "String"
        if code[j].opcode is Op.COERCE:
            return self.abc.full_name_of(code[j].args[0])
        return None

    def activation_slot_type(self, method, code, slot) -> str | None:
        """The declared type of a slot of the method's activation object (which holds the local
        variables that closures use). Slots are typed, so every value stored in one is coerced to
        its type. Only for methods whose scope pushes have the usual shape, where getscopeobject 1
        is always the activation: `this` and the activation, and in each exception handler, those
        two again and the exception."""
        pushes = self._scope_pushes(code)
        handlers = pushes[2:]
        if pushes[:2] != ["this", "activation"] or handlers != ["this", "activation", "catch"] * (len(handlers) // 3):
            return None
        body = self.abc.bodies.get(self.unit.local(method))
        slots = [trait for trait in (body.traits if body else ()) if trait.kind in VALUE_TRAIT_KINDS]
        if any(trait.slot_id == 0 for trait in slots):
            return None     # slot ids assigned by position, which this doesn't handle
        types = {self.movie.value_type(trait, self.abc) for trait in slots if trait.slot_id == slot}
        return types.pop() if len(types) == 1 else None

    def _scope_pushes(self, code) -> list[str | None]:
        """What each pushscope in the method pushes: "this", "activation", "catch" or None (other)"""
        code = _significant(code)
        registers = {local_register(c) for a, b, c in zip(code, code[1:], code[2:])     # newactivation; dup; setlocal N
                     if a.opcode is Op.NEWACTIVATION and b.opcode is Op.DUP and c.opcode in SETLOCALS}
        pushes = []
        for i, ins in enumerate(code):
            if ins.opcode in (Op.PUSHSCOPE, Op.PUSHWITH):
                j = i - 1   # what is pushed, past the copies kept on the way (dup, dup; setlocal N)
                while j >= 1 and (code[j].opcode is Op.DUP or code[j].opcode in SETLOCALS and code[j - 1].opcode is Op.DUP):
                    j -= 1 if code[j].opcode is Op.DUP else 2
                pushed = code[j].opcode if j >= 0 and ins.opcode is Op.PUSHSCOPE else None
                if pushed in GETLOCALS and pushed is not Op.GETLOCAL0 and local_register(code[j]) in registers:
                    pushed = Op.NEWACTIVATION
                pushes.append(None if pushed is None else
                              {Op.GETLOCAL0: "this", Op.NEWACTIVATION: "activation", Op.NEWCATCH: "catch"}.get(pushed))
        return pushes

    # --- fl.motion ---

    def find_static_motion_hosts(self) -> set[str] | None:
        """The classes whose constructors set up fl.motion animations, if every motion in the file
        is static: a MotionBase with a duration of 1 frame, as Flash generates for a 3D transform
        that doesn't change. None if any motion may not be, or is made some other way (from XML,
        another class, or a name)."""
        movie, abc = self.movie, self.abc
        motion_names = {name.rsplit(".", 1)[-1] for name in movie.superclass if name.startswith(MOTION_PACKAGE)}
        motion_names.add("motion_internal")

        hosts = set()
        for method, code in self.code.items():
            if movie.owner_name(method, "").startswith(MOTION_PACKAGE) or any(ins.opcode is Op.NEWCLASS for ins in code):
                continue    # the library itself, and script initializers (which define the classes)
            if any(ins.opcode is Op.PUSHSTRING and ("<Motion" in abc.strings[ins.args[0]] or "fl.motion" in abc.strings[ins.args[0]])
                   for ins in code):
                return None
            used = {self.name(ins) for ins in code if ins.opcode in CLASS_NAMING_OPS
                    and self.name(ins) in motion_names}
            if not used:
                continue
            if used - STATIC_MOTION_NAMES:
                return None
            motions = [ins for ins in code if ins.opcode is Op.CONSTRUCTPROP and self.name(ins) == "MotionBase"]
            durations = [integer_constant(abc, code[skip_no_ops_backwards(code, j - 1)]) for j, ins in enumerate(code)
                         if ins.opcode is Op.SETPROPERTY and self.name(ins) == "duration"]
            if any(ins.args[1] for ins in motions) or len(durations) != len(motions) or set(durations) - {1}:
                return None
            if method in movie.static_methods or method not in movie.class_of_method:
                return None
            hosts.add(movie.class_of_method[method])
        return hosts

    # --- Code identity (see MovieAnalysis.code_hash) ---

    def _normalized_code(self, method) -> str:
        code = self.code.get(method, [])
        kept = [ins for ins in code if ins.opcode not in SKIPPABLE_OPS]
        end = code[-1].end if code else 0
        position = {end: len(kept)}  # code offset -> index in kept
        index = len(kept)
        for ins in reversed(code):
            if ins.opcode not in SKIPPABLE_OPS:
                index -= 1
            position[ins.offset] = index    # a skipped instruction stands for the next one kept

        lines = []
        for ins in kept:
            if ins.is_branch or ins.is_lookupswitch:
                # Unreachable code (e.g. after a switch) can jump past the end
                operands = [position[min(target, end)] for target in ins.jump_targets()]
            else:
                operands = [self._operand(ins, k, value) for k, value in enumerate(ins.args)]
            lines.append(" ".join([ins.name, *map(str, operands)]))
        return "\n".join(lines)

    def _operand(self, ins: Instruction, k: int, value: int):
        """An instruction operand, with constant pool and multiname indices resolved"""
        abc = self.abc
        if k == 0 and OPERANDS[ins.opcode] in ("m", "mu"):
            # Without the namespace: compilers refer to the same property in different ways
            return abc.name_of(value)
        pools = {Op.PUSHSTRING: abc.strings, Op.PUSHINT: abc.ints, Op.PUSHUINT: abc.uints, Op.PUSHDOUBLE: abc.doubles,
                 Op.PUSHNAMESPACE: [abc.strings[name] for _, name in abc.namespaces]}
        if ins.opcode in pools:
            return repr(pools[ins.opcode][value])
        if k == 0 and ins.opcode in (Op.NEWFUNCTION, Op.NEWCLASS, Op.CALLMETHOD, Op.CALLSTATIC):
            return "#"  # an index into the method or class list, which shifts when other code changes
        return value
