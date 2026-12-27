import os
import re
from typing import Dict, Type, Any, List
from abc import ABC, abstractmethod

# Global registry dict to hold all registered analyzers
ANALYZER_REGISTRY: Dict[str, Type["AnalyzerBase"]] = {}

_CLOSING_TAG_LINE = re.compile(
    r"^[ \t]*(?:<|&lt;)/think(?:>|&gt;)[ \t]*$", re.IGNORECASE | re.MULTILINE
)
_LEADING_THINK_BLOCK = re.compile(
    r"^(?:<|&lt;)think(?:>|&gt;).*?(?:<|&lt;)/think(?:>|&gt;)",
    re.IGNORECASE | re.DOTALL,
)
# How the reasoning of the models used so far begins.
_REASONING_START = re.compile(
    r"(?:<|&lt;)think(?:>|&gt;)"
    r"|\W*(?:Here(?:['’]s| is) a thinking process|Thinking Process:)"
    r"|(?:\d+\.\s+)?\W*(?:Analyze|Deconstruct)\b[^\n]{0,40}"
    r"\b(?:Request|Input|Text|Prompt|Task)\b[^\n]{0,5}:"
    r"|\d+\.\s+\*\*(?:Identify|Extract|Draft|Evaluate|Synthesize)[^\n]*:\*\*"
    r"|The user wants (?:me to|an?|the)\b[^\n]{0,60}\bsummar",
    re.IGNORECASE,
)


class AnalyzerBase(ABC):
    """
    Base class for all file analyzers.
    Every plugin must inherit from this class and implement the `analyze` method.
    """

    def __init__(self, **kwargs: Any):
        self.config = kwargs

    def should_run(
        self, file_path: str, mime_type: str, context: Dict[str, Any]
    ) -> bool:
        """
        Determines whether this analyzer should execute for the given file and context.
        Can be overridden by plugins to implement conditional execution.
        """
        return True

    def _strip_thinking(self, response: str) -> str:
        """
        Returns the answer without the model's reasoning.

        The server normally separates the two, but it can split at the wrong place
        when the reasoning quotes a think tag. Raises ValueError if the text still
        starts with reasoning, because the answer's start can't be found reliably.
        """
        if not response:
            return ""

        # A closing tag on its own line ends the reasoning. Tags quoted inside a
        # sentence are ordinary text.
        answer = _CLOSING_TAG_LINE.split(response)[-1].strip()
        answer = _LEADING_THINK_BLOCK.sub("", answer).strip()

        if _REASONING_START.match(answer):
            raise ValueError("LLM returned its reasoning instead of a clean answer.")

        return answer

    @abstractmethod
    async def analyze(
        self, file_path: str, mime_type: str, context: Dict[str, Any]
    ) -> Dict[str, Any]:
        """
        Perform analysis on the given file.

        Args:
            file_path: The absolute path to the file.
            mime_type: The detected MIME type of the file.
            context: A dictionary containing results from previous analyzers and global config.

        Returns:
            Dict containing the analysis results.
        """
        pass


def register_analyzer(name: str, depends_on: List[str] = None, version: str = "1.0"):
    """
    Decorator to register an analyzer class in the global registry.

    Args:
        name: A unique string identifier for this analyzer.
        depends_on: A list of names of other analyzers this depends on.
        version: The version string for this plugin logic (e.g "1.0").
    """

    def decorator(cls: Type[AnalyzerBase]):
        if not issubclass(cls, AnalyzerBase):
            raise TypeError(
                f"Registered class {cls.__name__} must inherit from AnalyzerBase"
            )

        cls._analyzer_name = name
        cls._depends_on = depends_on or []
        cls._analyzer_version = version
        ANALYZER_REGISTRY[name] = cls
        return cls

    return decorator


def get_ordered_analyzers() -> List[tuple]:
    """
    Returns a list of (name, class) tuples sorted topologically
    based on their depends_on definitions.
    """
    ordered = []
    visited = set()
    visiting = set()

    def visit(name: str):
        if name in visited:
            return
        if name in visiting:
            raise ValueError(f"Circular dependency detected involving {name}")
        visiting.add(name)

        cls = ANALYZER_REGISTRY.get(name)
        if cls:
            for dep in getattr(cls, "_depends_on", []):
                if dep in ANALYZER_REGISTRY:
                    visit(dep)

        visiting.remove(name)
        visited.add(name)
        if cls:
            ordered.append((name, cls))

    for name in sorted(ANALYZER_REGISTRY.keys()):
        visit(name)

    return ordered


def load_plugins(plugin_dir: str):
    """
    Dynamically discover and import all Python files in the given directory.
    This triggers the @register_analyzer decorators in those files.

    Args:
        plugin_dir: The directory containing plugin modules.
    """
    if not os.path.exists(plugin_dir):
        return

    for filename in os.listdir(plugin_dir):
        if filename.endswith(".py") and not filename.startswith("__"):
            module_name = filename[:-3]
            # Assuming plugin_dir is relative to the project root, or we need to construct the full module path
            # For a standard install, assuming src.plugins is the package
            # A more robust approach might be needed depending on package structure
            # if we just want to import it to trigger decorators, we can dynamically load it from path

            import importlib.util

            module_path = os.path.join(plugin_dir, filename)
            spec = importlib.util.spec_from_file_location(
                f"plugins.{module_name}", module_path
            )
            if spec and spec.loader:
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)
