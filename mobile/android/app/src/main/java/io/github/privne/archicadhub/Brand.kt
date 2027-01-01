package io.github.privne.archicadhub

import android.content.Context
import android.graphics.Color
import android.graphics.Typeface
import android.graphics.drawable.GradientDrawable
import android.util.TypedValue
import android.view.Gravity
import android.view.View
import android.view.ViewGroup
import android.widget.Button
import android.widget.EditText
import android.widget.LinearLayout
import android.widget.TextView

/**
 * The application's own look, for the screens that are drawn by code rather than by the page.
 *
 * Black and gold, the Play typeface, and a text size a person can read across the room. Every
 * screen starts below the status bar: a phone's clock is not a place to put a heading.
 */
object Brand {

    val black = Color.parseColor("#05060A")
    val panel = Color.parseColor("#0E0C08")
    val panelLight = Color.parseColor("#17140C")
    val gold = Color.parseColor("#D4AF37")
    val goldBright = Color.parseColor("#F0D78C")
    val goldDim = Color.parseColor("#7A5F1E")
    val ink = Color.parseColor("#E9E6DF")
    val muted = Color.parseColor("#8B8F98")

    private var boldFace: Typeface? = null
    private var regularFace: Typeface? = null

    fun bold(context: Context): Typeface = boldFace ?: Typeface.createFromAsset(
        context.assets, "fonts/play-bold-subset.ttf").also { boldFace = it }

    fun regular(context: Context): Typeface = regularFace ?: Typeface.createFromAsset(
        context.assets, "fonts/play-regular-subset.ttf").also { regularFace = it }

    fun dp(context: Context, value: Number): Int = TypedValue.applyDimension(
        TypedValue.COMPLEX_UNIT_DIP, value.toFloat(), context.resources.displayMetrics).toInt()

    /** The height of the status bar, so content can start under it instead of behind it. */
    fun statusBar(context: Context): Int = runCatching {
        val id = context.resources.getIdentifier("status_bar_height", "dimen", "android")
        if (id > 0) context.resources.getDimensionPixelSize(id) else dp(context, 24)
    }.getOrDefault(dp(context, 24))

    // ------------------------------------------------------------------- building blocks
    fun column(context: Context): LinearLayout = LinearLayout(context).apply {
        orientation = LinearLayout.VERTICAL
        setBackgroundColor(black)
        val side = dp(context, 20)
        val gap = dp(context, 14)
        val tail = dp(context, 24)
        fun pad(top: Int, under: Int) = setPadding(side, top + gap, side, under + tail)
        pad(statusBar(context), 0)
        @Suppress("DEPRECATION")
        setOnApplyWindowInsetsListener { view, insets ->
            // Android 15 draws every screen edge to edge: the bars are transparent and the
            // insets say how tall they are. Older phones have already moved the content down,
            // and then the insets arrive as zeroes.
            pad(insets.systemWindowInsetTop, insets.systemWindowInsetBottom)
            insets
        }
    }

    fun title(context: Context, text: String): TextView = TextView(context).apply {
        this.text = text
        typeface = bold(context)
        setTextColor(goldBright)
        textSize = 21f
        letterSpacing = 0.06f
        setPadding(0, 0, 0, dp(context, 4))
    }

    fun note(context: Context, text: String): TextView = TextView(context).apply {
        this.text = text
        typeface = regular(context)
        setTextColor(muted)
        textSize = 14f
        setLineSpacing(0f, 1.25f)
        setPadding(0, dp(context, 2), 0, dp(context, 10))
    }

    fun field(context: Context, hint: String): EditText = EditText(context).apply {
        this.hint = hint
        typeface = regular(context)
        setTextColor(ink)
        setHintTextColor(Color.parseColor("#5E6068"))
        textSize = 17f
        setSingleLine(true)
        setPadding(dp(context, 14), dp(context, 12), dp(context, 14), dp(context, 12))
        background = GradientDrawable().apply {
            cornerRadius = dp(context, 10).toFloat()
            setColor(panelLight)
            setStroke(dp(context, 1), goldDim)
        }
    }

    /** A dark button with gold lettering; the primary one is gold with black lettering. */
    fun button(context: Context, text: String, primary: Boolean = false, onClick: () -> Unit): Button =
        Button(context).apply {
            this.text = text
            typeface = bold(context)
            textSize = 15f
            letterSpacing = 0.04f
            isAllCaps = false
            setTextColor(if (primary) black else goldBright)
            background = GradientDrawable().apply {
                cornerRadius = dp(context, 10).toFloat()
                setColor(if (primary) gold else panelLight)
                setStroke(dp(context, 1), if (primary) goldBright else goldDim)
            }
            stateListAnimator = null
            setPadding(dp(context, 12), dp(context, 14), dp(context, 12), dp(context, 14))
            layoutParams = LinearLayout.LayoutParams(
                ViewGroup.LayoutParams.MATCH_PARENT, ViewGroup.LayoutParams.WRAP_CONTENT,
            ).apply { bottomMargin = dp(context, 10) }
            setOnClickListener { onClick() }
        }

    fun divider(context: Context): View = View(context).apply {
        setBackgroundColor(Color.parseColor("#221C10"))
        layoutParams = LinearLayout.LayoutParams(
            ViewGroup.LayoutParams.MATCH_PARENT, dp(context, 1),
        ).apply {
            topMargin = dp(context, 6)
            bottomMargin = dp(context, 14)
        }
    }

    fun centre(text: TextView) {
        text.gravity = Gravity.CENTER_HORIZONTAL
    }
}
