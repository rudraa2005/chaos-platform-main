"""
ARC++ Action Space Generator
============================
Produces multiple valid recovery strategies based on the current failure 
context and operational constraints.
"""

import logging
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Any

# Add parent directory to path to import state_model and failure_analyzer
import sys
import os
sys.path.insert(0, os.path.dirname(__file__))
try:
    from state_model import SystemState, SystemConstraints
    from failure_analyzer import FailureContext
except ImportError:
    # Fallback for different execution contexts
    sys.path.insert(0, os.path.abspath(os.path.dirname(__file__)))
    from state_model import SystemState, SystemConstraints
    from failure_analyzer import FailureContext

logger = logging.getLogger("orchestrator.generator")


@dataclass
class Action:
    """A single recovery strategy."""
    action_type: str        # e.g., restart_service, scale_up
    target_service: str     # e.g., backend
    metadata: Dict[str, Any] = field(default_factory=dict)
    valid: bool = True
    reason: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return {
            "action_type": self.action_type,
            "target_service": self.target_service,
            "metadata": self.metadata,
            "valid": self.valid,
            "reason": self.reason
        }


class ActionGenerator:
    """
    Generates a space of potential recovery actions based on failure context
    and filters them against system constraints.
    """

    def __init__(self):
        # Map failure types to potential action types
        self.strategy_map = {
            "resource_issue": ["scale_up", "restart_service", "do_nothing"],
            "dependency_failure": ["restart_dependency", "reroute_traffic", "restart_service", "do_nothing"],
            "network_issue": ["reroute_traffic", "do_nothing"],
            "application_failure": ["restart_service", "rollback_deployment", "do_nothing"],
            "cascading_failure": ["restart_dependency", "scale_up", "reroute_traffic", "do_nothing"],
            "unknown": ["restart_service", "do_nothing"]
        }

    def generate(self, 
                 failure_context: FailureContext, 
                 state: SystemState, 
                 constraints: SystemConstraints) -> List[Action]:
        """
        Main entry point to generate the action space.
        """
        ftype = failure_context.failure_type
        potential_types = self.strategy_map.get(ftype, self.strategy_map["unknown"])
        
        actions = []
        for atype in potential_types:
            action = Action(
                action_type=atype,
                target_service=failure_context.root_cause_service if "dependency" in atype else failure_context.affected_services[0]
            )
            
            # Apply constraint filtering
            self._validate_action(action, state, constraints)
            actions.append(action)
            
        return actions

    def _validate_action(self, action: Action, state: SystemState, constraints: SystemConstraints):
        """
        Checks if an action is valid given the current system state and constraints.
        """
        if action.action_type == "scale_up":
            if state.pod_count >= constraints.max_replicas:
                action.valid = False
                action.reason = f"Already at max replicas ({constraints.max_replicas})"
        
        elif action.action_type == "rollback_deployment":
            # In a real system, we'd check for the existence of a previous version.
            # Mirroring a 'no rollback available' condition for demonstration if requested.
            if action.metadata.get("has_rollback") is False:
                action.valid = False
                action.reason = "No stable previous version available for rollback"

        elif action.action_type == "restart_service":
            # Mocking a check if wait period is required
            if state.timestamp.second % 2 == 1: # Arbitrary demo logic
                pass # Just an example of state-based validation
        
        # Ensure do_nothing is always valid
        if action.action_type == "do_nothing":
            action.valid = True
