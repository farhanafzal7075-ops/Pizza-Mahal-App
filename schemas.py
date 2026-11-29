"""Pydantic schemas for Pizza Mahal menu, brand identity, visual ingestion, and WhatsApp orders."""

from __future__ import annotations

from typing import Literal
from pydantic import BaseModel, Field


class ThemeTokens(BaseModel):
    primary: str = "#D91424"
    gold: str = "#F5C518"
    crownAccent: str = "#D4DF20"
    darkSurface: str = "#0D0D0F"
    cardDark: str = "#17171C"
    lightSurface: str = "#FAFAFA"
    cardLight: str = "#FFFFFF"
    whatsappGreen: str = "#25D366"


class BranchConfig(BaseModel):
    brandName: str = "Pizza Mahal"
    tagline: str = "Royal Taste • Freshly Baked"
    address: str = "Kasur Road, Near Insaf City Main Gate, Chowk Hujra Shah Muqeem"
    primaryPhone: str = "0300-2909229"
    primaryWhatsApp: str = "923002909229"
    secondaryPhone: str = "0312-6786229"
    secondaryWhatsApp: str = "923126786229"
    socialFacebook: str = "Pizzamahal"
    currency: str = "Rs."
    logoPath: str = "/static/brand/logo_dark.png"
    headerLogoPath: str = "/static/brand/logo_header.png"
    theme: ThemeTokens = Field(default_factory=ThemeTokens)


class PriceOption(BaseModel):
    size: str
    price: int


class MenuCategory(BaseModel):
    id: str
    title: str
    subtitle: str
    icon: str
    isHighlighted: bool = False


class MenuItem(BaseModel):
    id: str
    name: str
    categoryId: str
    subCategory: str
    description: str
    image: str
    flavors: list[str] = Field(default_factory=list)
    prices: list[PriceOption]
    badge: str | None = None
    isDeal: bool = False
    dealIncludes: list[str] = Field(default_factory=list)
    dealPizzaCount: int = 0
    dealPizzaSize: str | None = None


class MenuSnapshot(BaseModel):
    version: int = 1
    updatedAt: str
    sourcePdf: str
    sourceLogo: str
    branch: BranchConfig
    categories: list[MenuCategory]
    items: list[MenuItem]


class OrderItemInput(BaseModel):
    itemId: str
    name: str
    size: str
    flavor: str | None = None
    quantity: int = Field(ge=1)
    unitPrice: int = Field(ge=0)
    notes: str | None = None


class OrderSubmission(BaseModel):
    deliveryType: Literal["delivery", "pickup"]
    customerName: str = Field(min_length=2)
    customerPhone: str = Field(min_length=7)
    deliveryAddress: str | None = None
    orderNotes: str | None = None
    items: list[OrderItemInput] = Field(min_length=1)


class OrderResponse(BaseModel):
    orderRef: str
    totalAmount: int
    whatsappNumber: str
    whatsappMessage: str
    whatsappDeepLink: str
    whatsappWebLink: str


class MenuItemUpsert(BaseModel):
    name: str = Field(min_length=1)
    categoryId: str = Field(min_length=1)
    subCategory: str = Field(min_length=1)
    description: str = Field(min_length=1)
    image: str = Field(min_length=1)
    flavors: list[str] = Field(default_factory=list)
    prices: list[PriceOption] = Field(min_length=1)
    badge: str | None = None
    isDeal: bool = False
    dealIncludes: list[str] = Field(default_factory=list)


class BranchUpdate(BaseModel):
    brandName: str = Field(min_length=1)
    tagline: str = Field(min_length=1)
    address: str = Field(min_length=3)
    primaryPhone: str = Field(min_length=5)
    primaryWhatsApp: str = Field(min_length=8)
    secondaryPhone: str = Field(min_length=5)

