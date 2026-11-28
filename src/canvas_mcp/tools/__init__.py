"""Tool modules for Canvas MCP server."""

from .assignments import (
    register_educator_assignment_tools,
    register_shared_assignment_tools,
)
from .courses import (
    register_course_tools,
    register_educator_course_tools,
    register_shared_content_tools,
)
from .discovery import register_discovery_tools
from .discussions import (
    register_educator_discussion_tools,
    register_shared_discussion_tools,
)
from .enrollment import register_enrollment_tools
from .generic import register_generic_tools
from .files import register_educator_file_tools, register_shared_file_tools
from .modules import register_educator_module_tools, register_shared_module_tools
from .pages import register_educator_page_crud_tools, register_page_tools
from .rubrics import register_rubric_tools
from .self_identity import register_self_identity_tools

__all__ = [
    'register_generic_tools',
    'register_course_tools',
    'register_discovery_tools',
    'register_enrollment_tools',
    'register_educator_assignment_tools',
    'register_educator_course_tools',
    'register_educator_discussion_tools',
    'register_educator_file_tools',
    'register_educator_module_tools',
    'register_educator_page_crud_tools',
    'register_page_tools',
    'register_rubric_tools',
    'register_self_identity_tools',
    'register_shared_assignment_tools',
    'register_shared_content_tools',
    'register_shared_discussion_tools',
    'register_shared_file_tools',
    'register_shared_module_tools',
]
