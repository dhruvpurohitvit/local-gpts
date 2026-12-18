import os
import re

from backend.model_config import model_for

class TaskRouter:
    IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp", ".gif"}
    CODE_EXTENSIONS = {".py", ".js", ".java", ".cpp", ".c", ".html", ".css", ".sql", ".sh", ".json"}
    TEXT_EXTENSIONS = {".txt", ".md", ".csv"}
    PDF_EXTENSIONS = {".pdf"}

    VISION_KEYWORDS = ["image", "photo", "picture", "screenshot", "diagram", "graph", "chart", "visual"]
    
    CODING_PATTERNS = [
        r"\bwrite.*?code\b",
        r"\bcreate.*?code\b",
        r"\bgenerate.*?code\b",
        r"\bgive me.*?code\b",
        r"\bprovide.*?code\b",
        r"\b(?:python|java|javascript|js|c\+\+|cpp|c|html|css|sql) (?:program|code|script)\b",
        r"\bwrite.*?(?:python|java|javascript|js|c\+\+|cpp|c) (?:program|code|script)\b",
        r"\bgenerate.*?(?:python|java|javascript|js|c\+\+|cpp|c) (?:program|code|script)\b",
        r"\bwrite (?:a )?program in (?:python|java|javascript|js|c\+\+|cpp|c)\b",
        r"\bcreate (?:a )?program in (?:python|java|javascript|js|c\+\+|cpp|c)\b",
        r"\bsolve .* in (?:python|java|javascript|js|c\+\+|cpp|c)\b",
        r"\bimplement .* in (?:python|java|javascript|js|c\+\+|cpp|c)\b",
        r"\bdebug (?:this )?code\b",
        r"\bfix (?:this )?code\b",
        r"\brefactor (?:this )?code\b",
        r"\bexplain this code\b",
        r"\brun (?:this )?(?:code|program|script)\b",
    ]

    def route(self, prompt: str, file_path: str = None) -> str:
        """Return the model tag for this request (see backend/model_config.py)."""
        return model_for(self.route_role(prompt, file_path))

    def route_role(self, prompt: str, file_path: str = None) -> str:
        prompt_lower = prompt.lower() if prompt else ""

        if file_path:
            ext = os.path.splitext(file_path)[1].lower()
            if ext in self.IMAGE_EXTENSIONS or ext in self.PDF_EXTENSIONS:
                return "vision"
            if ext in self.CODE_EXTENSIONS:
                return "coder"
            return "general"

        if any(kw in prompt_lower for kw in self.VISION_KEYWORDS):
            return "vision"

        for pattern in self.CODING_PATTERNS:
            if re.search(pattern, prompt_lower, re.IGNORECASE):
                return "coder"

        return "general"