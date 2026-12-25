# -*- coding: utf-8 -*-
"""
API客户端模块 - 支持多LLM提供商

优化内容 (v3.0.0):
- 抽象API层，支持多个LLM提供商
- 支持OpenAI、硅基流动、通义千问、智谱AI、DeepSeek等
- 细化异常处理（区分网络错误、超时、API错误等）
- 添加指数退避重试机制
- 集成API限流保护
"""

import json
import random
import time
import logging
from typing import Optional, List, Dict, Any, Tuple
from core.config import Config
from core.rate_limiter import RateLimiter
from core.performance import PerformanceMonitor
from core.llm_providers import (
    BaseLLMProvider, LLMProviderError, LLMResponse,
    get_provider, get_all_providers, PROVIDER_REGISTRY
)


logger = logging.getLogger(__name__)


# 兼容旧代码
class APIError(LLMProviderError):
    """API调用错误（兼容旧代码）"""
    pass


def exponential_backoff(attempt: int, base_delay: float = 1.0, max_delay: float = 30.0) -> float:
    """计算指数退避延迟时间
    
    Args:
        attempt: 当前重试次数（从0开始）
        base_delay: 基础延迟时间（秒）
        max_delay: 最大延迟时间（秒）
    
    Returns:
        延迟时间（秒），带有随机抖动
    """
    delay = min(base_delay * (2 ** attempt), max_delay)
    # 添加随机抖动（±25%）
    jitter = delay * 0.25 * (random.random() * 2 - 1)
    return max(0.1, delay + jitter)


class APIClient:
    """API客户端类 - 支持多LLM提供商"""
    
    _instance = None
    
    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._init_client()
        return cls._instance
    
    def _init_client(self):
        """初始化客户端"""
        self.config = Config()
        self._rate_limiter = RateLimiter()
        self._perf_monitor = PerformanceMonitor()
        self._provider: Optional[BaseLLMProvider] = None
        
        # 重试配置
        self._max_retries = 3
        self._base_delay = 1.0
        
        # 初始化提供商
        self._init_provider()
        
        # 其他进程改了密钥、服务商等配置后，自动重新初始化
        self.config.on_change(lambda _event: self._init_provider())
    
    def _init_provider(self):
        """初始化LLM提供商"""
        provider_name = self.config.get("llm_provider", "siliconflow")
        api_key = self.config.get("api_key", "")
        api_url = self.config.get("api_base_url", "")
        model = self.config.get("model_name", "")
        
        if api_key:
            try:
                provider_class = get_provider(provider_name)
                self._provider = provider_class(
                    api_key=api_key,
                    api_url=api_url if api_url else None,
                    model=model if model else None,
                    timeout=self.config.get("api_timeout", 30)
                )
                logger.info(f"已初始化LLM提供商: {provider_class.display_name}")
            except ValueError as e:
                logger.warning(f"初始化提供商失败: {e}，将使用默认提供商")
                self._provider = None
        else:
            self._provider = None
    
    def switch_provider(self, provider_name: str, api_key: str = None, 
                       api_url: str = None, model: str = None) -> bool:
        """切换LLM提供商
        
        Args:
            provider_name: 提供商名称
            api_key: API密钥（可选，不提供则使用配置中的）
            api_url: API地址（可选）
            model: 模型名称（可选）
        
        Returns:
            是否切换成功
        """
        try:
            provider_class = get_provider(provider_name)
            key = api_key or self.config.get("api_key", "")
            
            if not key:
                logger.error("切换提供商失败：未提供API密钥")
                return False
            
            self._provider = provider_class(
                api_key=key,
                api_url=api_url,
                model=model,
                timeout=self.config.get("api_timeout", 30)
            )
            
            # 保存配置
            self.config.set("llm_provider", provider_name)
            if api_key:
                self.config.set("api_key", api_key)
            if api_url:
                self.config.set("api_base_url", api_url)
            if model:
                self.config.set("model_name", model)
            
            logger.info(f"已切换到LLM提供商: {provider_class.display_name}")
            return True
            
        except ValueError as e:
            logger.error(f"切换提供商失败: {e}")
            return False
    
    def get_current_provider(self) -> Optional[Dict[str, Any]]:
        """获取当前提供商信息"""
        if not self._provider:
            return None
        return {
            "name": self._provider.name,
            "display_name": self._provider.display_name,
            "api_url": self._provider.api_url,
            "model": self._provider.model,
            "supported_models": self._provider.supported_models,
        }
    
    @staticmethod
    def get_available_providers() -> List[Dict[str, Any]]:
        """获取所有可用的提供商列表"""
        return get_all_providers()

    def is_configured(self) -> bool:
        """检查API是否已配置"""
        api_key = self.config.get("api_key", "")
        return bool(api_key) and self._provider is not None
    
    def chat(self, messages: list, history_len: int = 0, context_len: int = 0) -> Tuple[str, Optional[str]]:
        """调用模型生成回复
        
        Returns:
            (给客户看的回复, 失败原因)，成功时失败原因为 None
        """
        if not self.is_configured():
            return "抱歉，AI 客服尚未启用，请转人工客服。", "未配置 API 密钥"
        return self._call_api_messages(messages, history_len=history_len, context_len=context_len)

    def _call_api_messages(self, messages: list, history_len: int = 0,
                           context_len: int = 0) -> Tuple[str, Optional[str]]:
        """调用API（带重试和限流）"""
        last_error = None
        
        for attempt in range(self._max_retries):
            try:
                # 限流检查
                if not self._rate_limiter.acquire_chat(timeout=30.0):
                    logger.warning("API限流：请求过于频繁，请稍后重试")
                    return "抱歉，请求过于频繁，请稍后重试。", "请求过于频繁"
                
                return self._do_api_call(messages, history_len, context_len), None
                
            except LLMProviderError as e:
                last_error = e
                if not e.retryable or attempt >= self._max_retries - 1:
                    break
                
                delay = exponential_backoff(attempt, self._base_delay)
                logger.warning("API调用失败（尝试 %d/%d），%s秒后重试: %s", 
                             attempt + 1, self._max_retries, f"{delay:.1f}", str(e))
                time.sleep(delay)
                
            except Exception as e:
                last_error = e
                logger.exception("API调用异常")
                break
        
        # 所有重试都失败
        error_msg = str(last_error) if last_error else "未知错误"
        return f"抱歉，服务暂时不可用：{error_msg}", error_msg
    
    def _do_api_call(self, messages: list, history_len: int = 0, context_len: int = 0) -> str:
        """执行实际的API调用"""
        import time as time_module
        start_time = time_module.perf_counter()
        success = False
        
        if not self._provider:
            self._init_provider()
            if not self._provider:
                raise LLMProviderError("未配置LLM提供商", retryable=False)
        
        model = self._provider.model
        max_tokens = self.config.get("max_tokens", 2048)
        temperature = self.config.get("temperature", 0.7)

        logger.info(
            "调用API: %s, 模型: %s, history_len=%s, context_len=%s",
            self._provider.display_name,
            model,
            history_len,
            context_len,
        )
        
        try:
            response = self._provider.chat(
                messages=messages,
                max_tokens=max_tokens,
                temperature=temperature
            )
            
            content = response.content
            logger.info("API回复成功，长度: %s", len(content))
            success = True
            return content
            
        finally:
            # 记录性能指标
            duration = time_module.perf_counter() - start_time
            self._perf_monitor.record("chat_api", duration, success, {
                "provider": self._provider.name if self._provider else "unknown",
                "model": model if self._provider else "unknown",
                "history_len": history_len,
                "context_len": context_len
            })
    
    def get_recommended_questions(self) -> list:
        """获取推荐问题列表"""
        return [
            "如何申请退货退款？",
            "我的订单什么时候发货？",
            "物流信息在哪里查看？",
            "有什么优惠活动吗？",
            "商品尺码怎么选择？",
            "支持哪些支付方式？",
            "如何联系人工客服？",
            "商品质量有保障吗？"
        ]
    
    def test_connection(self) -> tuple:
        """
        测试API连接
        
        Returns:
            (成功与否, 消息)
        """
        if not self.is_configured():
            return False, "未配置API密钥"
        
        if not self._provider:
            return False, "未初始化LLM提供商"
        
        return self._provider.test_connection()
    
    def reload_provider(self) -> None:
        """重新加载提供商（配置变更后调用）"""
        self._init_provider()
