package io.github.privne.archicadhub

import android.animation.ValueAnimator
import android.app.Activity
import android.content.Context
import android.content.Intent
import android.graphics.BlurMaskFilter
import android.graphics.Color
import android.graphics.LinearGradient
import android.graphics.Paint
import android.graphics.Shader
import android.graphics.Typeface
import android.os.Bundle
import android.view.Gravity
import android.view.View
import android.view.animation.LinearInterpolator
import android.widget.FrameLayout
import android.widget.ImageView
import android.widget.TextView
import kotlin.math.PI
import kotlin.math.sin

/**
 * Заставка: чёрное золото, название и подпись внизу.
 *
 * Она не исчезает по таймеру — только по первому касанию. Название не стоит на месте: по буквам
 * идёт полоса света, а вокруг них дышит золотое свечение. Всё нарисовано кодом, поэтому
 * анимация плавная на любом экране; фон — единственная картинка в приложении.
 */
class SplashActivity : Activity() {

    private var opened = false

    override fun onCreate(savedInstanceState: Bundle?) {
        super.onCreate(savedInstanceState)

        bleedUnderTheBars()

        val bold = face("fonts/play-bold-subset.ttf")
        val regular = face("fonts/play-regular-subset.ttf")
        val root = FrameLayout(this)

        root.addView(ImageView(this).apply {
            scaleType = ImageView.ScaleType.CENTER_CROP
            setImageResource(R.drawable.splash_bg)
        }, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.MATCH_PARENT))

        root.addView(ShimmerLabel(this, "ARCHICAD-HUB", bold), FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.MATCH_PARENT, FrameLayout.LayoutParams.WRAP_CONTENT).apply {
            gravity = Gravity.CENTER
        })

        root.addView(TextView(this).apply {
            text = getString(R.string.splash_developer)
            typeface = regular
            textSize = 12f
            setTextColor(0xFFC0A468.toInt())
            letterSpacing = 0.12f
            maxLines = 1
            gravity = Gravity.CENTER
        }, FrameLayout.LayoutParams(
            FrameLayout.LayoutParams.WRAP_CONTENT, FrameLayout.LayoutParams.WRAP_CONTENT).apply {
            gravity = Gravity.BOTTOM or Gravity.CENTER_HORIZONTAL
            bottomMargin = (52 * resources.displayMetrics.density).toInt()
        })

        setContentView(root)
        root.isClickable = true
        root.setOnClickListener { openApplication() }
    }

    /** Первое касание — и приложение начинается. */
    override fun onTouchEvent(event: android.view.MotionEvent): Boolean {
        if (event.actionMasked == android.view.MotionEvent.ACTION_DOWN) {
            openApplication()
            return true
        }
        return super.onTouchEvent(event)
    }

    private fun openApplication() {
        if (opened) return
        opened = true
        startActivity(Intent(this, MainActivity::class.java))
        @Suppress("DEPRECATION")
        overridePendingTransition(android.R.anim.fade_in, android.R.anim.fade_out)
        finish()
    }

    /** Картинка идёт от края до края, под статусной строкой и навигационной панелью. */
    @Suppress("DEPRECATION")
    private fun bleedUnderTheBars() {
        window.decorView.systemUiVisibility = (View.SYSTEM_UI_FLAG_LAYOUT_STABLE
                or View.SYSTEM_UI_FLAG_LAYOUT_FULLSCREEN)
        window.statusBarColor = Color.TRANSPARENT
        window.navigationBarColor = Color.BLACK
    }

    private fun face(path: String): Typeface =
        Typeface.createFromAsset(assets, path)

    /** Название с бегущим отблеском: рисуется заново на каждом кадре. */
    private class ShimmerLabel(
        context: Context,
        private val label: String,
        face: Typeface,
    ) : View(context) {

        private val density = resources.displayMetrics.density
        private val paint = Paint(Paint.ANTI_ALIAS_FLAG).apply {
            typeface = face
            textAlign = Paint.Align.CENTER
            letterSpacing = 0.22f
        }
        private val halo = Paint(paint).apply {
            color = 0xFFE8C46A.toInt()
            maskFilter = BlurMaskFilter(18f * density, BlurMaskFilter.Blur.NORMAL)
        }

        /** 0 → 1: где сейчас светлая полоса. */
        private var shift = 0f

        private val sweep = ValueAnimator.ofFloat(0f, 1f).apply {
            duration = 3200L
            interpolator = LinearInterpolator()
            repeatMode = ValueAnimator.RESTART
            repeatCount = ValueAnimator.INFINITE
            addUpdateListener { frame ->
                shift = frame.animatedValue as Float
                invalidate()
            }
        }

        init {
            paint.textSize = 34f * density
            halo.textSize = paint.textSize
        }

        override fun onAttachedToWindow() {
            super.onAttachedToWindow()
            sweep.start()
        }

        override fun onDetachedFromWindow() {
            super.onDetachedFromWindow()
            sweep.cancel()
        }

        override fun onSizeChanged(width: Int, height: Int, oldWidth: Int, oldHeight: Int) {
            super.onSizeChanged(width, height, oldWidth, oldHeight)
            // Название должно уместиться на любом экране: ужимаем, пока не влезет.
            val room = width - 32f * density
            var size = 34f * density
            paint.textSize = size
            while (paint.measureText(label) > room && size > 10f * density) {
                size -= density
                paint.textSize = size
            }
            halo.textSize = size
        }

        override fun onDraw(canvas: android.graphics.Canvas) {
            val width = width.toFloat()
            val baseline = height / 2f + paint.textSize * 0.34f

            // Свечение вокруг букв: дышит вместе с полосой света.
            halo.alpha = (76 + 40 * sin(shift * 2.0 * PI).toFloat()).toInt()
            canvas.drawText(label, width / 2f, baseline, halo)

            // Сама полоса: тёмное золото → свет → тёмное золото.
            val band = width * (shift * 2.2f - 0.6f)
            val half = width * 0.30f
            paint.shader = LinearGradient(
                band - half, 0f, band + half, 0f,
                intArrayOf(
                    0xFF7A5F1E.toInt(), 0xFFC9A227.toInt(), 0xFFFFF0BE.toInt(),
                    0xFFC9A227.toInt(), 0xFF7A5F1E.toInt(),
                ),
                floatArrayOf(0f, 0.34f, 0.5f, 0.66f, 1f),
                Shader.TileMode.CLAMP,
            )
            canvas.drawText(label, width / 2f, baseline, paint)
            paint.shader = null
        }
    }
}
