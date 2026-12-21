# Copyright Contributors to the Packit project.
# SPDX-License-Identifier: MIT

"""
The global RPM macro context: inspecting (#Macros.dump()), expanding
(#Macros.expand()) and defining/removing macros.
"""

import collections
import functools
import re
from enum import IntEnum
from typing import List, Optional

import rpm

from specfile.context_management import capture_stderr
from specfile.exceptions import MacroRemovalException, RPMException
from specfile.formatter import formatted

MAX_REMOVAL_RETRIES = 20


class MacroLevel(IntEnum):
    """
    Level (source) of a macro definition, mirroring RPM's internal macro levels.
    Lower values take precedence over higher ones when a macro is looked up.
    """

    BUILTIN = -20
    """Built into RPM itself."""

    DEFAULT = -15
    """Defined by RPM's default configuration."""

    MACROFILES = -13
    """Loaded from macro files (e.g. `/usr/lib/rpm/macros`, `~/.rpmmacros`)."""

    RPMRC = -11
    """Loaded from `rpmrc` files."""

    CMDLINE = -7
    """Defined on the command line."""

    TARBALL = -5
    """Defined from a source tarball."""

    SPEC = -3
    """Defined in the spec file itself."""

    OLDSPEC = -1
    """Defined in the spec file, superseded by a later definition at the same level."""

    GLOBAL = 0
    """Defined globally, e.g. via #Macros.define()."""

    @classmethod
    def _missing_(cls, value: object) -> Optional["MacroLevel"]:
        # ALT Linux uses old rpm 4.13.0.1 with a pushMacro(level - 1) bug.
        if value == -14:
            return cls.MACROFILES
        return None


class Macro(collections.abc.Hashable):
    """
    Class that represents a RPM macro.

    Attributes:
        name: Name of the macro.
        options: Options (parameters) of the macro.
        body: Macro body.
        level: #MacroLevel (source).
        used: Indicates that the macro has been used (expanded).
    """

    def __init__(
        self,
        name: str,
        options: Optional[str],
        body: str,
        level: MacroLevel,
        used: bool,
    ) -> None:
        self.name = name
        self.options = options
        self.body = body
        self.level = level
        self.used = used

    def _key(self) -> tuple:
        return self.name, self.options, self.body, self.level, self.used

    def __hash__(self) -> int:
        return hash(self._key())

    def __eq__(self, other: object) -> bool:
        if not isinstance(other, Macro):
            return NotImplemented
        return self._key() == other._key()

    @formatted
    def __repr__(self) -> str:
        return (
            f"Macro({self.name!r}, {self.options!r}, {self.body!r}, "
            f"{self.level!r}, {self.used!r})"
        )


class Macros:
    """
    Class for working with RPM macros in the global (as opposed to spec file-local)
    macro context, i.e. the one that `rpm` Python bindings operate on directly.
    """

    @staticmethod
    def _parse(dump: List[str]) -> List[Macro]:
        """
        Parses macros in the format of _%dump_ output.

        Args:
            dump: List of lines in the same format as what the _%dump_ macro outputs
                  to stderr, including newline characters.

        Returns:
            List of #Macro instances.
        """
        # last line contains only summary
        dump.pop()
        macro_regex = re.compile(
            r"^\s*(?P<l>-?\d+)(?P<u>=|:) (?P<n>\w+)(?P<o>\(.+?\))?\t(?P<b>.*)$"
        )
        result = []
        while dump:
            line = dump.pop(0)
            # join long lines split by \
            while line.endswith("\\\n"):
                line = line[:-2] + dump.pop(0)
            # get rid of newline characters
            line = line[:-1]
            m = macro_regex.match(line)
            if m:
                result.append(
                    Macro(
                        m.group("n"),
                        m.group("o"),
                        m.group("b"),
                        MacroLevel(int(m.group("l"))),
                        m.group("u") == "=",
                    )
                )
            elif result:
                if result[-1].body:
                    result[-1].body += "\n"
                result[-1].body += line
        return result

    @classmethod
    def dump(cls) -> List[Macro]:
        """
        Dumps all macros defined in the global context.

        This is not 100% accurate, since macros can be defined multiple times,
        but only the last definition is listed.

        Returns:
            List of #Macro instances.
        """
        with capture_stderr() as stderr:
            rpm.expandMacro("%dump")
        return cls._parse([line.decode() for line in stderr])

    @staticmethod
    def expand(expression: str, safe: bool = True) -> str:
        """
        Expands an expression in the global context.

        Args:
            expression: Expression to expand.
            safe: Whether to disable macro manipulation during expansion.

        Returns:
            Expanded expression.

        Raises:
            RPMException: If expansion error occurs.
        """
        cleanups = []
        if safe:
            # override macros that can affect other macros
            # this should avoid any side-effects caused by the expansion
            for macro in ("global", "define", "undefine"):
                rpm.addMacro(macro, "%{nil}")
                cleanups.append(functools.partial(rpm.delMacro, macro))
        try:
            try:
                with capture_stderr() as stderr:
                    return rpm.expandMacro(expression)
            except rpm.error as e:
                raise RPMException(stderr=stderr) from e
        finally:
            while cleanups:
                cleanups.pop(0)()

    @classmethod
    def remove(cls, macro: str) -> None:
        """
        Removes all definitions of a macro in the global context.

        Args:
            macro: Macro name.

        Raises:
            MacroRemovalException: If there were too many unsuccessful
                retries to remove the macro.
        """
        # Ideally, we would loop until the macro is defined, however in rpm
        # 4.16, expanding parametrized macros may throw an exception
        # which would result in an infinite loop. Limit the number of iterations.
        retry = 0
        while retry < MAX_REMOVAL_RETRIES:
            rpm.delMacro(macro)
            try:
                if (
                    cls.expand(f"%{{{macro}}}", safe=False)
                    == f"%{{{macro.replace('%%', '%')}}}"
                ):
                    break
            except RPMException:
                # the macro can't be expanded, but it still exists
                retry += 1
                continue
        else:
            raise MacroRemovalException(
                f"Max attempts for removal ({MAX_REMOVAL_RETRIES}) exceeded"
            )

    @classmethod
    def define(cls, macro: str, body: str) -> None:
        """
        Defines a macro in the global context.

        Removes all existing definitions first. It is not possible to define a macro
        with options. The new macro will always have #MacroLevel.OLDSPEC level.

        Args:
            macro: Macro name.
            body: Macro body.
        """
        cls.remove(macro)
        rpm.addMacro(macro, body)

    @classmethod
    def reinit(cls, level_threshold: MacroLevel = MacroLevel.RPMRC) -> None:
        """
        Reinitializes macros in the global context.

        Args:
            level_threshold: Only macros up to this level remain defined.
        """
        # reset everything, including macros
        rpm.reloadConfig()
        for macro in cls.dump():
            if macro.level > level_threshold:
                cls.remove(macro.name)
