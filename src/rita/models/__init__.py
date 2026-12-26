"""RITA SQLAlchemy ORM models — imports all model classes to register with Base.metadata."""
from .positions import PositionModel
from .paper_positions import PaperPositionModel
from .orders import OrderModel
from .snapshots import SnapshotModel
from .trades import TradeModel
from .portfolio import PortfolioModel
from .manoeuvres import ManoeuvreModel
from .backtest import BacktestRunModel, BacktestResultModel
from .training import TrainingRunModel, TrainingMetricModel
from .model_registry import ModelRegistryModel
from .alerts import AlertModel
from .audit import AuditLogModel
from .market_data import MarketDataCacheModel
from .config_overrides import ConfigOverrideModel
from .risk import RiskTimelineModel
from .instrument import InstrumentModel
from .user import UserModel
from .mcp_call import MCPCallModel
from .agent_builds import AgentBuildRunModel, AgentBuildAgentModel
from .commentary_log import CommentaryLogModel
from .api_call_log import ApiCallLogModel
from .login_event import LoginEventModel
from .user_portfolio_key import UserPortfolioKeyModel
from .user_portfolio import UserPortfolioModel
from .user_hedge_plan import UserHedgePlanModel
from .user_hedge_plan_history import UserHedgePlanHistoryModel
from .user_retirement_plan import UserRetirementPlanModel
from .user_retirement_plan_history import UserRetirementPlanHistoryModel
from .fno_import import (
    FnoImportRunModel, FnoLedgerEntryModel, FnoPnlChargeModel, FnoPnlLineModel, FnoTradeModel,
)
from .fno_upload import (
    FnoRoundTripModel, FnoRoundTripSetModel, FnoUploadSetModel, FnoUploadTradeModel,
)
from .agent_performance import AgentPerformance
from .nse_option_bhav import NseOptionBhavModel
from .jarvis import JarvisMessageModel, JarvisSessionModel, UserJourneyModel
from .algo import AlgoModel
from .man_group_assignment import ManGroupAssignmentModel
from .man_pnl_history import ManPnlHistoryModel
from .man_closed_leg import ManClosedLegModel
from .man_event import ManEventModel
from .kite_daily_candle import KiteDailyCandleModel
from .app_error_event import AppErrorEventModel
from .aws_ops import AwsInstanceSnapshotModel, AwsCostDailyModel
from .risk_reward import RRTradeLevelModel, RRTradeModel

__all__ = [
    "FnoUploadSetModel",
    "FnoUploadTradeModel",
    "FnoRoundTripSetModel",
    "FnoRoundTripModel",
    "PositionModel",
    "PaperPositionModel",
    "OrderModel",
    "SnapshotModel",
    "TradeModel",
    "PortfolioModel",
    "ManoeuvreModel",
    "BacktestRunModel",
    "BacktestResultModel",
    "TrainingRunModel",
    "TrainingMetricModel",
    "ModelRegistryModel",
    "AlertModel",
    "AuditLogModel",
    "MarketDataCacheModel",
    "ConfigOverrideModel",
    "RiskTimelineModel",
    "InstrumentModel",
    "UserModel",
    "MCPCallModel",
    "AgentBuildRunModel",
    "AgentBuildAgentModel",
    "CommentaryLogModel",
    "ApiCallLogModel",
    "LoginEventModel",
    "UserPortfolioKeyModel",
    "UserPortfolioModel",
    "UserHedgePlanModel",
    "UserHedgePlanHistoryModel",
    "UserRetirementPlanModel",
    "UserRetirementPlanHistoryModel",
    "FnoImportRunModel",
    "FnoTradeModel",
    "FnoPnlLineModel",
    "FnoPnlChargeModel",
    "FnoLedgerEntryModel",
    "AgentPerformance",
    "NseOptionBhavModel",
    "UserJourneyModel",
    "JarvisSessionModel",
    "JarvisMessageModel",
    "AlgoModel",
    "ManGroupAssignmentModel",
    "ManPnlHistoryModel",
    "ManClosedLegModel",
    "ManEventModel",
    "KiteDailyCandleModel",
    "AppErrorEventModel",
    "AwsInstanceSnapshotModel",
    "AwsCostDailyModel",
    "RRTradeModel",
    "RRTradeLevelModel",
]
