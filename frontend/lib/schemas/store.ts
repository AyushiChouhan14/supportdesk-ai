import { z } from "zod"

export const orderStatusSchema = z.enum([
  "placed",
  "packed",
  "shipped",
  "out_for_delivery",
  "delivered",
  "cancelled",
])
export type OrderStatus = z.infer<typeof orderStatusSchema>

const paise = z.number().int().nonnegative()

export const variantSchema = z.object({
  id: z.string(),
  size: z.string(),
  colour: z.string(),
  stock: z.number().int().nonnegative(),
})
export type Variant = z.infer<typeof variantSchema>

export const productSummarySchema = z.object({
  id: z.string(),
  sku: z.string(),
  name: z.string(),
  category: z.string(),
  price_paise: paise,
  image_url: z.string().nullable(),
  in_stock: z.boolean(),
})
export type ProductSummary = z.infer<typeof productSummarySchema>

export const productDetailSchema = productSummarySchema.extend({
  description: z.string(),
  variants: z.array(variantSchema),
})
export type ProductDetail = z.infer<typeof productDetailSchema>

export const productPageSchema = z.object({
  items: z.array(productSummarySchema),
  total: z.number().int().nonnegative(),
  limit: z.number().int().positive(),
  offset: z.number().int().nonnegative(),
})
export type ProductPage = z.infer<typeof productPageSchema>

export const orderSummarySchema = z.object({
  id: z.string(),
  order_number: z.string(),
  status: orderStatusSchema,
  total_paise: paise,
  placed_at: z.string(),
  delivered_at: z.string().nullable(),
  item_count: z.number().int().nonnegative(),
  preview_name: z.string().nullable(),
  preview_image_url: z.string().nullable(),
})
export const orderListSchema = z.array(orderSummarySchema)
export type OrderSummary = z.infer<typeof orderSummarySchema>

export const orderItemSchema = z.object({
  id: z.string(),
  product_id: z.string(),
  product_name: z.string(),
  category: z.string(),
  image_url: z.string().nullable(),
  size: z.string(),
  colour: z.string(),
  quantity: z.number().int().positive(),
  price_paise: paise,
  line_total_paise: paise,
})
export type OrderItem = z.infer<typeof orderItemSchema>

export const timelineStepSchema = z.object({
  status: orderStatusSchema,
  reached: z.boolean(),
  at: z.string().nullable(),
})
export type TimelineStep = z.infer<typeof timelineStepSchema>

export const orderDetailSchema = z.object({
  id: z.string(),
  order_number: z.string(),
  status: orderStatusSchema,
  total_paise: paise,
  placed_at: z.string(),
  delivered_at: z.string().nullable(),
  cancelled_at: z.string().nullable(),
  items: z.array(orderItemSchema),
  timeline: z.array(timelineStepSchema),
})
export type OrderDetail = z.infer<typeof orderDetailSchema>
